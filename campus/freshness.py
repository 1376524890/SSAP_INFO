"""Apply age only to dated, short-lived web announcements, never to unknown dates."""
from calendar import monthrange
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
import re
import unicodedata

from campus.version_payload import parse_date, document_deadline, event_window

DURABLE = re.compile(r"学校简介|学院简介|学校概况|学院概况|学院列表|学院设置|机构设置|历史沿革|院系列表|办法|细则|规定|条例|规则|章程|制度|政策|指南|指引|规程|规范|标准|手册|流程|常见问题|修订|废止|失效|长期有效|现行有效")
TRANSIENT = re.compile(r"讲坛|论坛|报告会|招聘|招募|征集|选拔|遴选|录取名单|名单|开放日|宣讲|评选|开幕|闭幕|举办|召开|开展|通知|公告|申报|招生简章|报名|竞赛|讲座|宣讲会|招聘会|公示|活动预告|招标|中标|采购公告|比赛报名|报名通知|考试安排|放假通知|新闻|顺利举行|圆满结束|成功举办|结项|结题|立项|一览表|申请表|申请书|推荐书|评审|统计表|汇总表|报名表|登记表|审批表|考核表|预算表|决算表|课表|课程表|安排表|日程|议程")
YEAR = re.compile(r"(?:19|20)\d{2}\s*年")


def anniversary(day, years):
    # The day after the anniversary, including leap-day publications.
    if day.year + years >= 9999:
        return date.max
    year = day.year + years
    return date(year, day.month, min(day.day, monthrange(year, day.month)[1])) + timedelta(days=1)


CAMPUS_TIME = ZoneInfo("Asia/Shanghai")


def lifecycle(title, category, issued, expires, today, *, usefulness="uncertain", cutoff=None, now=None):
    protected = bool(DURABLE.search(title))
    keyword = bool(TRANSIENT.search(title))
    transient = not protected and (keyword or category in ("新闻", "活动"))
    if usefulness == "durable":
        # A title naming a past year and a one-off batch (名单, 申请表 …) expires by age even when
        # the information Agent called it durable (2026-12-19: 2014 年度教改课题结题申请表).
        transient = not protected and keyword and bool(YEAR.search(title))
    elif usefulness == "temporary" and not protected:
        transient = True
    dated = issued and issued.year > 1
    purge = anniversary(issued, 10) if dated and (transient or expires) else date.max
    archive = date.max
    if expires:
        archive = expires + timedelta(days=1) if expires < date.max else date.max
        # Never discard an explicitly valid document.
        purge = max(archive, purge)
    elif dated and transient:
        archive = anniversary(issued, 5)
    if today >= purge:
        return "withdrawn", date.max
    if today >= archive or (cutoff and now and now >= cutoff):
        return "archived", purge
    return "published", archive


def historical(title, issued, today, body=""):
    day = date.fromisoformat(issued) if isinstance(issued, str) else issued
    deadline = document_deadline(body)
    return lifecycle(title, "", day, date.fromisoformat(deadline) if deadline else None, today)[0] == "withdrawn"


def refresh(db, day, *, version_id=None, force=False, archive_only=False):
    """Run inside a transaction. Keep review originals and version audit records."""
    now = datetime.now(CAMPUS_TIME)
    # Stream the first migration in small blocks even for large collections.
    with db.cursor(name="campus_freshness_review") as rows:
        rows.itersize = 64
        rows.execute("""
        SELECT v.id,v.title,v.category,v.body,v.effective_on,v.expires_on,v.state,v.deadline_reviewed,
               v.activity_at, v.activity_end_at, v.keywords, v.search_summary,
               (SELECT t.version_evidence->>'usefulness' FROM material_review_tickets t WHERE t.version_id=v.id),
               (SELECT max(p.issued) FROM material_review_tickets t JOIN web_pages p ON p.ticket=t.id
                WHERE t.version_id=v.id AND p.attachment_name='')
        FROM campus_versions v
        WHERE (%s::bigint IS NULL OR v.id=%s)
          AND (%s OR v.freshness_due IS NULL OR v.freshness_due<=%s OR (v.state='archived' AND v.archive_terms IS NULL)
               OR (v.state IN ('published','pending') AND v.event_cutoff<=%s))
          AND (v.state IN ('published','archived') OR (v.state='pending' AND EXISTS
             (SELECT 1 FROM material_review_tickets t WHERE t.version_id=v.id AND t.status='approved')))
          AND v.wall_observation_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM ssap_catalog_links d WHERE d.catalog_id=v.id)
          AND NOT EXISTS (SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id)
        ORDER BY v.id FOR UPDATE OF v SKIP LOCKED
        """, (version_id, version_id, force, day, now))
        _apply(db, rows, day, now, archive_only)


def _apply(db, rows, day, now, archive_only):
    for row in rows:
        vid, title, category, body, start, end, state, reviewed, begins, finishes, keywords, summary, usefulness, issued = row
        header = re.search(r"(?m)^(?:发文日期|发布时间|发布日期)[：:]([^\n]+)", body)
        stamp = parse_date(header[1]) if header else ""
        issued = issued or (date.fromisoformat(stamp) if stamp else start)
        if not end and not reviewed:
            deadline = document_deadline(body)
            if deadline and date.fromisoformat(deadline) >= start:
                end = date.fromisoformat(deadline)
        cutoff = None
        if not reviewed:
            _, last = event_window(body)
            if finishes:
                event = finishes
            elif "T" in last:
                event = datetime.fromisoformat(last)
            elif last:
                # A date without a clock time: the material stays current through that whole day and is
                # archived by the next night's refresh, not at midnight before the event.
                event = datetime.combine(date.fromisoformat(last), time(23, 59, 59), tzinfo=CAMPUS_TIME)
            else:
                event = None
            event_day = event.astimezone(CAMPUS_TIME).date() if event else None
            if event_day and event_day >= start and (not end or event_day == end):
                end, cutoff = event_day, event
        target, due = lifecycle(title, category, issued, end, day, usefulness=usefulness,
                                cutoff=cutoff, now=now)
        if archive_only and target == "withdrawn":
            target, due = "archived", day
        if state == "archived" and target == "published":
            # A correction must never republish a version over a newer release.
            if db.execute("SELECT 1 FROM campus_versions WHERE document=(SELECT document FROM campus_versions WHERE id=%s) AND state='published'", (vid,)).fetchone():
                target = "superseded"
        if target == "published" and state == "pending":
            target = "pending"
        terms = None
        if target == "archived":
            terms = archive_terms(" ".join((title, *keywords, summary[:160])))
        # archived_on is when the archive library starts counting its year; a row that was archived
        # before the column existed keeps the day campus/schema.sql backfilled.
        db.execute("""UPDATE campus_versions SET archive_terms=%s,state=%s,expires_on=%s,freshness_due=%s,event_cutoff=%s,
                      archived_on=CASE WHEN %s='archived' THEN COALESCE(archived_on,%s) ELSE NULL END
                      WHERE id=%s""", (terms, target, end, due, cutoff, target, day, vid))
        if target != state:
            db.execute("""UPDATE campus_dify_index SET requested_by=NULL,next_attempt=now()
                          WHERE version_id=%s""", (vid,))
            db.execute("""INSERT INTO campus_audit(action,target,operator) VALUES (%s,%s,'freshness')""",
                       ({"archived": "expire", "withdrawn": "retention-remove"}.get(target, target), str(vid)))


def canonical(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def issued_on(row):
    # Daily collections move web_pages into history. The original crawler
    # envelope stays with the approved version even after a job is restarted.
    if row["web_issued"]:
        return row["web_issued"]
    if not (row["document"].startswith("web-") and row["version"].startswith("web-")):
        return None
    lines = row["body"].split("\n", 3)
    if (len(lines) == 4 and lines[1].startswith("原文链接：") and lines[2].startswith("发文日期：")
            and not lines[3].lstrip().startswith("来源网页：")):
        return parse_date(lines[2]) or None
    return None


def rank(rows, ids, today):
    # Dify supplies relevance order. Keep it inside each age group.
    positions = {key: i for i, key in enumerate(ids)}
    def priority(row):
        old = row["category"] != "政策" and historical(row["title"], issued_on(row), today)
        return old, positions[row["id"]]
    result, seen = [], set()
    for row in sorted(rows, key=priority):
        body = row["body"]
        if issued_on(row):
            body = re.sub(r"(?m)^原文链接：https?://[^\n]+\n(?=发文日期：)", "", body, count=1)
        signature = (row["publisher"], row["category"], row["audience"], row["effective_on"],
                     row["expires_on"], canonical(row["title"]), canonical(body))
        if signature not in seen:
            seen.add(signature)
            row.pop("web_issued")
            result.append(row)
    return result


def archive_terms(text):
    """Bounded Chinese bigrams and Latin words for the archive directory."""
    words = re.findall(r"[一-鿿]+|[a-z0-9]{2,48}", unicodedata.normalize("NFKC", text).casefold())
    terms = {}
    for word in words:
        if word.isascii():
            if word not in {"the", "of", "in", "to", "for", "and"}:
                terms[word] = None
        else:
            for i in range(len(word) - 1):
                terms[word[i:i + 2]] = None
    return list(terms)[:128]
