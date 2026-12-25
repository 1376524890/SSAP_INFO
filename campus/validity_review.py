"""Re-read the time evidence of filed materials through the Dify validity-review workflow.

The information Agent's date fields never reached ``campus_versions`` (every approved ticket had an
empty ``expires_on``), so an event notice whose body carries its date in prose — 「会期：2026年9月22日」 —
stayed current forever. This job sends a bounded batch of date-bearing lines to a plain LLM, and
accepts from it only a date that really appears in the material's own text. The platform writes
``expires_on`` / ``event_cutoff`` and marks the version ``deadline_reviewed``, so ``campus_freshness``
archives it the night after its last day.
"""
import asyncio
from datetime import date
import logging
import os
import re

from psycopg import OperationalError

import campus.intake as campus_intake
from campus.version_payload import parse_date
from campus.store import CAMPUS_TIME, today
from identity import connect

logger = logging.getLogger(__name__)
LOCK = 7351129093
BATCH = 20


# Lines of the body that carry a date; everything else is left out of the prompt.
DATED = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|截止|有效期|延期|时间|会期|日程|议程")
DATE_LINE = re.compile(r"\d{4}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}\s*日?")
FULL_DATE = r"\d{4}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}"
# A date written without its year (「征文截止日期为9月1日」), and the words that make a material hold for one
# term or one school year only. The first review read neither: it passed on only lines with a full date, so such
# notices were filed as「no date」and stayed current forever (2026-12-17, 70 published pages).
MONTH_DAY = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日")
TERM = re.compile(r"本学期|这学期")
SCHOOL_YEAR = re.compile(r"本学年|这学年|本学年度|这学年度|(?:19|20)\d{2}\s*届")


def configured():
    return bool(os.getenv("DIFY_VALIDITY_REVIEW_KEY") and os.getenv("DIFY_CHAT_BASE_URL"))


def evidence(body):
    """Only the lines that carry a date or a period, in order, bounded: the LLM sees no unrelated text."""
    lines, seen = [], set()
    for raw in body.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()[:160]
        if not line or line in seen or not (DATE_LINE.search(line) or MONTH_DAY.search(line)
                                            or TERM.search(line) or SCHOOL_YEAR.search(line)):
            continue
        seen.add(line)
        lines.append(line)
        if len(lines) == 24:
            break
    return lines


def candidates(db):
    """Published or archived versions not yet reviewed whose text carries a dated line.

    A version with no dated line at all needs no model: there is nothing to read a date from, so it is
    marked reviewed on the spot and never counted as pending again.
    """
    rows = db.execute("""
        SELECT v.id, v.title, v.category, v.body, v.effective_on, v.expires_on, v.event_cutoff, v.state,
               (SELECT max(t.submitted_at)::date FROM material_review_tickets t WHERE t.version_id=v.id)
        FROM campus_versions v JOIN campus_documents d ON d.key=v.document
        JOIN campus_sources s ON s.key=d.source
        WHERE v.state IN ('published','archived') AND NOT v.deadline_reviewed AND s.active
          AND v.wall_observation_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM ssap_catalog_links t WHERE t.catalog_id=v.id)
          AND NOT EXISTS (SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id)
        ORDER BY v.state DESC, v.effective_on DESC, v.id DESC
    """).fetchall()
    dated, undated = [], []
    for row in rows:
        (dated if evidence(row[3]) else undated).append(row)
    if undated:
        with db.transaction():
            apply(db, [], today(), undated)
    return dated


def batch_payload(rows):
    items = []
    for row in rows:
        vid, title, category, body, effective, expires, cutoff, state = row[:8]
        item = {"id": vid, "title": title[:120], "category": category,
                "effective_on": effective.isoformat(), "lines": evidence(body)}
        if expires:
            item["expires_on"] = expires.isoformat()
        if cutoff:
            item["event_cutoff"] = cutoff.astimezone(CAMPUS_TIME).strftime("%Y-%m-%d %H:%M")
        if row[8:] and row[8]:
            item["filed_on"] = row[8].isoformat()
        items.append(item)
    return items


def year_less(body, end):
    """``end``'s month and day are written in the text; the year is not (or is the same one)."""
    for line in body.splitlines():
        for match in MONTH_DAY.finditer(line):
            if (int(match[1]), int(match[2])) != (end.month, end.day):
                continue
            full = parse_date(line[max(0, match.start() - 6):match.end()])
            if not full or full == end.isoformat():
                return True
    return False


def period_end(title, body, start, scope):
    """The last day of the term or the school year a material holds for, or None.

    The model names the scope from the material; the word itself must be in the title or the text, so a
    long-term page is not given an end date merely because it reads like a notice. An autumn term runs
    into January and its make-up exams into March; a school year ends on 30 June, as does the year of a
    graduating class (「2027届」).
    """
    if not start or scope not in ("term", "year"):
        return None
    text = title + "\n" + body
    if scope == "year" and SCHOOL_YEAR.search(text):
        graduating = re.search(r"(20\d{2})\s*届", title)
        if graduating and date(int(graduating[1]), 6, 30) >= start:
            return date(int(graduating[1]), 6, 30)
        return date(start.year + 1 if start.month >= 7 else start.year, 6, 30)
    if scope == "term" and TERM.search(text):
        if start.month == 1:
            return date(start.year, 3, 31)
        return date(start.year + 1, 3, 31) if start.month >= 9 else date(start.year, 8, 31)
    return None


def accepted(rows, proposal, day):
    """Keep the proposals the material's own text supports.

    Three kinds survive: a full date written in the text (not before the publishing date, not after today);
    a month and day written without the year, completed with the year the material was published or filed in
    (or the one after); and a term or school year the model names and the text mentions, whose last day the
    platform computes. A version that already has an expiry keeps it: the reviewer or the information Agent
    set it on purpose, and this job is not allowed to move it.
    """
    verdicts = {}
    for item in (proposal or {}).get("items") or []:
        try:
            verdicts[int(item.get("id"))] = item
        except (TypeError, ValueError):
            continue
    result = []
    for row in rows:
        vid, title, category, body, effective, expires, cutoff, state = row[:8]
        if expires or cutoff:
            continue
        item = verdicts.get(vid)
        if not item:
            continue
        # A page without a publishing date is anchored to the day it was filed.
        anchor = effective if effective and effective.year > 1 else (row[8] if row[8:] and row[8] else day)
        stamp = parse_date(item.get("end"))
        try:
            end = date.fromisoformat(stamp) if stamp else None
        except ValueError:
            end = None
        # A notice cannot expire before it is issued.
        if end and effective and effective.year > 1 and end < effective:
            continue
        scoped = None
        if end:
            # A full date must be in the text and must not lie in the future: a date the text does not justify yet.
            verbatim = end <= day and any(parse_date(line) == stamp for line in evidence(body))
            loose = str(end.year) in (str(anchor.year), str(anchor.year + 1)) and year_less(body, end)
            if not (verbatim or loose):
                continue
        else:
            scoped = period_end(title, body, anchor, item.get("scope"))
            if not scoped:
                continue
            end = scoped
        basis = str(item.get("basis") or "").strip()[:120]
        if scoped:
            basis = basis or "适用期间：" + ("本学期" if item.get("scope") == "term" else "本学年")
        confidence = item.get("confidence") if item.get("confidence") in ("high", "medium", "low") else "low"
        result.append((vid, end, basis, confidence))
    return result


def reopen(db, apply=False):
    """Give published materials reviewed as「no date」another read when the new rules can date them.

    Only those whose text carries a month and day without a year, or a term or school-year word, are
    returned to the queue; the others were judged correctly and are left alone.
    """
    rows = db.execute("""SELECT v.id, v.title, v.body FROM campus_versions v JOIN campus_documents d ON d.key=v.document
        JOIN campus_sources s ON s.key=d.source
        WHERE v.state='published' AND v.deadline_reviewed AND v.validity_confidence='none'
          AND v.expires_on IS NULL AND v.event_cutoff IS NULL AND s.active
          AND v.wall_observation_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM ssap_catalog_links t WHERE t.catalog_id=v.id)
          AND NOT EXISTS (SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id)""").fetchall()
    ids = [vid for vid, title, body in rows
           if MONTH_DAY.search(body) or TERM.search(title + body) or SCHOOL_YEAR.search(title + body)]
    if apply and ids:
        db.execute("UPDATE campus_versions SET deadline_reviewed=false WHERE id=ANY(%s)", (ids,))
        db.execute("INSERT INTO campus_audit(action,target,operator) VALUES ('validity-reopen',%s,'freshness')",
                   (f"{len(ids)} versions",))
    return ids


def apply(db, verdicts, day, rows=()):
    """Write the reviewed dates and mark the whole batch reviewed.

    A date the platform refused counts as reviewed too: the material was read and carries no
    event date, so it stays current until a reviewer or the age rule says otherwise. Without this
    the loop would take the same batch again and again.
    """
    for vid, *_ in rows:
        if vid not in {v[0] for v in verdicts}:
            db.execute("""UPDATE campus_versions SET deadline_reviewed=true, validity_reviewed_on=%s, validity_confidence='none'
                          WHERE id=%s AND NOT deadline_reviewed""", (day, vid))
    for vid, end, basis, confidence in verdicts:
        # No event_cutoff: the material stays current through its last day and the next night's
        # refresh archives it, which is the rule for every other dated material.
        db.execute("""
            UPDATE campus_versions SET expires_on=%s, deadline_reviewed=true,
              validity_reviewed_on=%s, validity_basis=%s, validity_confidence=%s,
              freshness_due=NULL, archive_terms=NULL
            WHERE id=%s AND NOT deadline_reviewed AND expires_on IS NULL AND event_cutoff IS NULL
        """, (end, day, basis, confidence, vid))
        db.execute("""
            UPDATE campus_dify_index SET validity_tagged=false, next_attempt=now()
            WHERE version_id=%s AND ready
        """, (vid,))
        db.execute("INSERT INTO campus_audit(action,target,operator) VALUES ('validity-review',%s,'freshness')", (str(vid),))
        logger.info("validity-review version=%s expires_on=%s confidence=%s basis=%s", vid, end, confidence, basis)


def run_batch(rows, day):
    payload = {"today": day.isoformat(), "items": batch_payload(rows)}
    proposal, run_id = campus_intake.run_workflow(
        payload, api_key=os.environ["DIFY_VALIDITY_REVIEW_KEY"], schema_only=True)
    return proposal, run_id


def step(db=None, *, limit=None):
    """Review one batch; return how many versions had their dates written."""
    if not configured():
        return 0
    owned = db is None
    db = db or connect().__enter__()
    try:
        if owned:
            db.autocommit = True
        if not db.execute("SELECT pg_try_advisory_lock(%s)", (LOCK,)).fetchone()[0]:
            return 0
        try:
            rows = candidates(db)[:limit or BATCH]
            if not rows:
                return 0
            proposal, _ = run_batch(rows, today())
            verdicts = accepted(rows, proposal, today())
            with db.transaction():
                apply(db, verdicts, today(), rows)
            return len(verdicts)
        finally:
            db.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
    finally:
        if owned:
            db.close()


async def run(stopped):
    """In the background: every unreviewed version, one batch at a time, until nothing is left."""
    while not stopped.is_set():
        try:
            worked = await asyncio.to_thread(step)
        except OperationalError:
            logger.exception("有效期复核暂时无法连接数据库")
            worked = False
        try:
            await asyncio.wait_for(stopped.wait(), timeout=1 if worked else 60)
        except TimeoutError:
            continue
