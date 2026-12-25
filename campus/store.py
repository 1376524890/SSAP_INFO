"""Authorization and approved knowledge queries shared by both portals."""
from datetime import datetime
from pathlib import Path
import re
import campus.freshness as campus_freshness
from zoneinfo import ZoneInfo

from fastapi import HTTPException

CAMPUS_TIME = ZoneInfo("Asia/Shanghai")
TOPICS = {
    "实习证明": ("实习证明", "实习盖章", "实习材料", "校外实习"),
    "就业签约": ("就业协议", "实习协议", "三方协议", "就业签约", "解约", "就业"),
    "学院活动": ("学院活动", "宣讲", "活动报名", "讲座", "活动"),
    "政策与办事": ("政策", "办事", "学籍", "奖助", "资助"),
}


def today():
    return datetime.now(CAMPUS_TIME).date()


def initialize(db):
    db.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
    campus_freshness.refresh(db, today())


def profile(db, user, *, insights=False):
    access = db.execute("""
        SELECT m.department,m.position,m.insights FROM identity_spaces m
          WHERE m.account_id=%(account_id)s AND m.role=%(role)s
        UNION ALL
        SELECT ca.department,ca.position,ca.insights FROM accounts a
          JOIN campus_access ca ON a.id=ca.account_id
          WHERE a.id=%(account_id)s AND a.role=%(role)s LIMIT 1
    """, user).fetchone()
    result = dict(user, department="", position="", insights=False)
    if access:
        result.update(zip(("department", "position", "insights"), access))
    if insights and (user["role"] not in ("teacher","admin") or not result["insights"] or not result["department"]):
        raise HTTPException(403, "当前账号没有研判数据权限")
    return result


MAX_EXCERPT = 1500
# A retrieval tool also hands over the passage the index matched. The Agent then reads a shorter
# head plus that passage instead of the head alone, so a row in the middle of a long roster is
# no longer cut off (2026-12-17: a student's award row sat at character 5,884 of a name list).
# The passage is only a hint: it is kept when it occurs in the platform's own body, and the
# text returned is always taken from that body, never from the index.
HEAD_WITH_PASSAGE = 500
PASSAGE_MARK = "……\n【命中片段】\n"


def _unspace(text):
    """``text`` without whitespace, and where each kept character sat in the original."""
    kept, offsets = [], []
    for index, char in enumerate(text):
        if not char.isspace():
            kept.append(char)
            offsets.append(index)
    return "".join(kept), offsets


class Body:
    """One authorized body, prepared for locating passages in it."""

    def __init__(self, body):
        self.body = body
        self.flat, self.offsets = _unspace(body)

    def locate(self, text, minimum=0.4):
        """Where ``text`` occurs in the body as (start, end), or None.

        Whitespace is ignored on both sides because the index may have collapsed or split it.
        A passage cut at a chunk boundary need not match as a whole: its lines are located one
        by one, and together they must account for ``minimum`` of the passage.
        """
        flat = self.flat
        needle, _ = _unspace(text or "")
        if len(needle) >= 4:
            found = flat.find(needle)
            if found >= 0:
                return self.offsets[found], self.offsets[found + len(needle) - 1] + 1
        first, last, covered = None, None, 0
        for line in str(text or "").splitlines():
            part, _ = _unspace(line)
            if len(part) < 8:
                continue
            at = flat.find(part)
            if at < 0:
                continue
            start, end = self.offsets[at], self.offsets[at + len(part) - 1] + 1
            if first is None:
                first, last = start, end
            elif start >= last:
                last = end
            else:
                continue
            covered += len(part)
        if first is None or covered < minimum * len(needle):
            return None
        return first, last

    def window(self, span, limit, context=1):
        """The whole lines around ``span``, one line of context on each side, within ``limit``."""
        body = self.body
        start = body.rfind("\n", 0, span[0]) + 1
        end = body.find("\n", span[1])
        end = len(body) if end < 0 else end
        for _ in range(context):
            previous = body.rfind("\n", 0, max(start - 1, 0))
            if previous < 0 and start == 0:
                break
            start = previous + 1
            following = body.find("\n", end + 1)
            end = len(body) if following < 0 else following
        if end - start > limit:
            # Too long to show whole (one very long line): keep a little before the hit and cut after it.
            start = max(start, span[0] - 120)
            end = min(end, start + limit)
        return body[start:end]


def excerpt(body, passages=()):
    """What a retrieval tool may read of one authorized body: never more than MAX_EXCERPT."""
    if not passages:
        return body[:MAX_EXCERPT]
    source = Body(body)
    head = body[:HEAD_WITH_PASSAGE]
    budget = MAX_EXCERPT - len(head) - len(PASSAGE_MARK) - sum(3 for _ in passages)
    found, spans = [], []
    for text in passages:
        span = source.locate(text)
        # A passage overlapping one already kept adds nothing.
        if span is None or any(span[0] < end and start < span[1] for start, end in spans):
            continue
        piece = source.window(span, max(budget, 0))
        if not piece.strip():
            continue
        found.append(piece)
        spans.append(span)
        budget -= len(piece)
        if budget <= 0:
            break
    if not found:
        return body[:MAX_EXCERPT]
    return (head + PASSAGE_MARK + "\n…\n".join(found))[:MAX_EXCERPT]


CURRENT ="v.state='published' AND (v.event_cutoff IS NULL OR v.event_cutoff>now()) AND (v.expires_on IS NULL OR v.expires_on >= %(today)s)"
ARCHIVED = "v.state='archived'"


ACCESS_SQL = """((%(role)s = 'teacher' AND (v.audience_roles && ARRAY['teacher','student']::text[]))
            OR (%(role)s = 'student' AND 'student' = ANY(v.audience_roles)
                AND v.category IN ('学工数据','通用知识','活动','办事指引','就业实习','官方入口','新闻','政策')))
          AND (v.department='' OR v.department=%(department)s OR
               (%(role)s='teacher' AND v.id IN (SELECT version_id FROM ssap_teacher_files() WHERE version_id IS NOT NULL)))
          AND (v.position = '' OR v.position = %(position)s)
          AND (%(insights)s OR (v.wall_observation_id IS NULL AND
              NOT EXISTS (SELECT 1 FROM ssap_catalog_links t WHERE t.catalog_id=v.id)
              AND NOT EXISTS (SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id)
          ))"""


def visibility(archive=False, both=False):
    condition = f"({CURRENT}) OR ({ARCHIVED})" if both else ARCHIVED if archive else CURRENT
    return f"""
        FROM campus_versions v JOIN campus_documents d ON v.document = d.key
        JOIN campus_sources s ON d.source = s.key
        LEFT JOIN campus_attachments a ON a.version_id = v.id
        WHERE s.active
          -- Only the version's own college scopes it: a source's college says who files and
          -- reviews under that source, not who may read what was filed.
          AND v.effective_on <= %(today)s AND ({condition})
          AND {ACCESS_SQL}
"""


VISIBLE_VERSION_SQL = visibility()


def allowed_ids(db, scope, ids, *, lock=False):
    if not ids:
        return set()
    query = "SELECT v.id " + visibility(both=True) + " AND v.id = ANY(%(ids)s) ORDER BY v.id"
    if lock:
        query += " FOR SHARE OF v,s"
    return {r[0] for r in db.execute(query, dict(scope, today=today(), insights=scope.get("insights", False), ids=list(ids))).fetchall()}


def archive_candidates(db, scope, query):
    """Search only the small historical directory and authorize before limiting results."""
    terms = campus_freshness.archive_terms(query)
    if not terms:
        return []
    sql = """
        SELECT v.id, (SELECT count(*) FROM unnest(h.archive_terms) AS term
                      WHERE term=ANY(%(terms)s::text[])) AS matches
        FROM campus_archive h JOIN campus_versions v ON v.id=h.id
        JOIN campus_documents d ON v.document=d.key JOIN campus_sources s ON d.source=s.key
        WHERE h.archive_terms && %(terms)s::text[] AND s.active
          AND v.effective_on<=%(today)s AND """ + ACCESS_SQL + """
        ORDER BY matches DESC, v.effective_on DESC, v.id DESC LIMIT 8
    """
    rows = db.execute(sql, dict(scope, today=today(), insights=scope.get("insights", False), terms=terms))
    return [vid for vid, matches in rows if matches >= min(3, (len(terms) + 2) // 3)]


def authorized_candidates(db, scope, ids, *, archive=False):
    """Candidate versions the caller may read, with the body the Agent needs.

    Called for a bounded candidate list returned by the Dify retrieval tool. The
    platform applies the same visibility rule as every citation check
    (``VISIBLE_VERSION_SQL``): published, in effect, source active, audience,
    department and position. Returns at most ``MAX_CANDIDATES`` rows.
    """
    ids = list(dict.fromkeys(int(i) for i in ids if isinstance(i, int) or isinstance(i, str) and i.isdigit()))[:MAX_CANDIDATES]
    if not ids:
        return []
    query = """
        SELECT v.id, v.title, v.category, v.keywords, v.search_summary, v.publisher, v.audience,
               v.state, v.event_cutoff, v.version, v.effective_on, v.expires_on, v.body, v.document,
               (SELECT max(p.issued) FROM material_review_tickets t JOIN web_pages p ON p.ticket=t.id
                 WHERE t.version_id=v.id AND p.attachment_name='') AS web_issued
    """ + visibility(archive) + " AND v.id = ANY(%(ids)s) ORDER BY v.id"
    cursor = db.execute(query, dict(scope, today=today(), insights=scope.get("insights", False), ids=ids))
    columns = [column.name for column in cursor.description]
    return campus_freshness.rank([dict(zip(columns, row)) for row in cursor.fetchall()], ids, today())


def materials(db, scope, *, category="", document="", search="", version_id=0, version_ids=None):
    rows = db.execute("""
        SELECT v.id, v.wall_observation_id, v.document, v.title, v.category, v.keywords, v.publisher, v.audience,
               v.state, v.event_cutoff, v.version, v.effective_on, v.expires_on,
               CASE WHEN a.version_id IS NOT NULL THEN '/api/citations/' || v.id
                    ELSE COALESCE(NULLIF(v.original_url, ''), '/api/citations/' || v.id) END AS original_url,
               v.official_url,
               v.body, v.activity_at, v.activity_end_at, v.location, s.name AS source
    """ + visibility(both=bool(version_id or version_ids)) + """
          AND (%(category)s = '' OR v.category = %(category)s)
          AND (%(document)s = '' OR v.document = %(document)s)
          AND (%(version_id)s = 0 OR v.id = %(version_id)s)
          AND (%(ids)s::bigint[] IS NULL OR v.id = ANY(%(ids)s::bigint[]))
          AND (%(search)s = '' OR strpos(lower(concat_ws(' ', v.title, v.publisher,
               array_to_string(v.keywords, ' '))), lower(%(search)s)) > 0)
        ORDER BY v.effective_on DESC, v.id DESC
    """, dict(scope, today=today(), insights=scope.get("insights", False), category=category, document=document, search=search, version_id=version_id, ids=version_ids))
    columns = [column.name for column in rows.description]
    return [dict(zip(columns, row)) for row in rows]


def materials_library(db, scope, *, category="", search="", offset=0, limit=40):
    """One page of the teacher library index, without bodies, plus the number of matches.

    Mirrors the admin inventory (``campus_admin.inventory``): the list carries only metadata so
    opening the library does not ship every document body; the reader asks for one version's
    body when it is opened. Filtering matches what the page used to do in the browser: 「校园墙
    明细」 is the wall-observation rows, the default view leaves them out unless a search word is
    given, and a search word also looks inside wall-observation bodies.
    """
    wall_only = category == "校园墙明细"
    filters = """
          AND (%(category)s = '' OR v.category = %(category)s)
          AND (NOT %(wall_only)s OR v.wall_observation_id IS NOT NULL)
          AND (%(wall_only)s OR %(search)s <> '' OR v.wall_observation_id IS NULL)
          AND (%(search)s = '' OR strpos(lower(concat_ws(' ', v.title, v.publisher,
               array_to_string(v.keywords, ' '))), lower(%(search)s)) > 0
               OR (v.wall_observation_id IS NOT NULL
                   AND strpos(lower(v.body), lower(%(search)s)) > 0))
    """
    params = dict(scope, today=today(), insights=scope.get("insights", False),
                  category="" if wall_only else category, wall_only=wall_only,
                  search=search.strip(), offset=max(offset, 0), limit=max(limit, 1))
    # The window count rides on the same scan: a separate count query repeats the expensive
    # teacher-files check in visibility() (about half a second each).
    rows = db.execute("""
        SELECT v.id, v.wall_observation_id, v.document, v.title, v.category, v.keywords, v.publisher, v.audience,
               v.state, v.event_cutoff, v.version, v.effective_on, v.expires_on,
               CASE WHEN a.version_id IS NOT NULL THEN '/api/citations/' || v.id
                    ELSE COALESCE(NULLIF(v.original_url, ''), '/api/citations/' || v.id) END AS original_url,
               v.official_url,
               v.activity_at, v.activity_end_at, v.location, s.name AS source,
               count(*) OVER() AS total
    """ + visibility() + filters + """
        ORDER BY v.effective_on DESC, v.id DESC LIMIT %(limit)s OFFSET %(offset)s
    """, params)
    columns = [column.name for column in rows.description]
    result = [dict(zip(columns, row)) for row in rows.fetchall()]
    if result:
        total = result[0]["total"]
        for row in result:
            row.pop("total", None)
    elif params["offset"]:
        total = db.execute("SELECT count(*) " + visibility() + filters, params).fetchone()[0]
    else:
        total = 0
    return result, total


def replacement_history(db, scope, current_ids):
    """Return only dates and version names for history within the caller's scope."""
    if not current_ids:
        return {}
    rows = db.execute("""
        SELECT current.id, prior.version, prior.superseded_on,
               replacement.version, replacement.title, prior.title
        FROM campus_versions current
        JOIN campus_documents d ON d.key=current.document
        JOIN campus_sources s ON s.key=d.source
        JOIN campus_versions prior ON prior.document=current.document AND prior.state='superseded'
        JOIN campus_versions replacement ON replacement.id=prior.superseded_by
        WHERE current.id=ANY(%(ids)s) AND current.state='published' AND s.active
          AND current.effective_on<=%(today)s AND (current.expires_on IS NULL OR current.expires_on>=%(today)s)
          AND %(role)s=ANY(current.audience_roles) AND %(role)s=ANY(prior.audience_roles)
          AND %(role)s=ANY(replacement.audience_roles)
          AND (current.department='' OR current.department=%(department)s)
          AND (prior.department='' OR prior.department=%(department)s)
          AND (replacement.department='' OR replacement.department=%(department)s)
          AND (current.position='' OR current.position=%(position)s)
          AND (prior.position='' OR prior.position=%(position)s)
          AND (replacement.position='' OR replacement.position=%(position)s)
        ORDER BY prior.superseded_on DESC, prior.id DESC
    """, dict(scope, ids=list(current_ids), today=today())).fetchall()
    result = {}
    for current_id, version, day, replacement, title, prior_title in rows:
        history = result.setdefault(current_id, [])
        if len(history) < 12:
            history.append({"version": version, "superseded_on": day.isoformat(),
                            "replaced_by": replacement, "replacement_title": title, "title": prior_title})
    return result


def reference_notice(row):
    if row["state"] != "archived":
        return ""
    if row.get("event_cutoff"):
        stamp = row["event_cutoff"].astimezone(CAMPUS_TIME).strftime("%Y-%m-%d %H:%M")
        return f"《{row['title']}》原定活动时间已过（北京时间 {stamp}），仅供参考。"
    if row["expires_on"]:
        return f"《{row['title']}》已过期（截止日期 {row['expires_on']}），仅供参考。"
    return f"《{row['title']}》发布时间较早，已超过五年，仅供参考。"


def answer_validity(answer, question, sources, history):
    """Include authoritative citation dates in the answer text."""
    notices = []
    for source in sources:
        version, starts, expires = source["version"], source["effective_on"], source["expires_on"]
        notice = f"《{source['title']}》 · 版本 {version} · {starts.isoformat()} 生效"
        if expires and 0 <= (expires - today()).days <= 14:
            notice += f"，将于 {expires.isoformat()} 失效"
        notices.append(notice + "。")
        asks_history = any(marker in question for marker in ("旧版", "旧规定", "废止", "取代", "原规定"))
        for old in history.get(source["id"], []):
            version_mentioned = re.search(r"(?<![A-Za-z0-9])" + re.escape(old["version"]) + r"(?![A-Za-z0-9])", question)
            if version_mentioned or asks_history:
                notices.append(f"《{old['title']}》版本 {old['version']} 已于 {old['superseded_on']} "
                               f"被《{old['replacement_title']}》版本 {old['replaced_by']} 取代。")
                if asks_history and not version_mentioned:
                    break
    return answer + ("\n\n" + "\n".join(dict.fromkeys(notices)) if notices else "")


def official_entry_url(row):
    """Link to a fresh permission/version check instead of a cached external URL."""
    return f"/api/citations/{row['id']}/official" if row.get("official_url") else None


def source_metadata(row):
    result = {key: row[key] for key in (
        "document", "title", "publisher", "audience", "version", "effective_on",
        "original_url", "official_url", "source",
    )}
    if row.get("state") == "archived":
        result.update(official_url=None, reference_notice=reference_notice(row), expires_on=row["expires_on"])
    return dict(result, citation_url=f"/api/citations/{row['id']}",
                service_guide=row["category"] == "办事指引",
                official_entry_url=official_entry_url(result | {"id": row["id"]}))


def service_fields(row):
    """Optional structured fields from editorial headings, not model output."""
    labels = ("适用对象", "所需材料", "办理步骤", "办理时限")
    fields = {label: [] for label in labels}
    heading = ""
    for line in row["body"].splitlines():
        match = re.fullmatch(r"#{1,6}\s+(.+?)\s*", line)
        if match:
            heading = match[1]
        elif heading in fields and line.strip():
            fields[heading].append(re.sub(r"^(?:[-*]|\d+[.、])\s+", "", line.strip()))
    return [{"label": label, "items": values} for label, values in fields.items()] if any(fields.values()) else []


def classify(question):
    return next((topic for topic, keywords in TOPICS.items()
                 if any(word in question for word in keywords)), "其他议题")


# Upper bound on the candidate list a retrieval tool may hand back for authorization.
MAX_CANDIDATES = 20
