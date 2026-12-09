"""Authorization and approved knowledge queries shared by both portals."""
from datetime import datetime
from pathlib import Path
import re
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
    db.execute(Path(__file__).with_name("campus.sql").read_text(encoding="utf-8"))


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
    if insights and (user["role"] != "teacher" or not result["insights"] or not result["department"]):
        raise HTTPException(403, "当前账号没有研判数据权限")
    return result


VISIBLE_VERSION_SQL = """
        FROM campus_versions v JOIN campus_documents d ON v.document = d.key
        JOIN campus_sources s ON d.source = s.key
        LEFT JOIN campus_attachments a ON a.version_id = v.id
        WHERE s.active AND (s.department = '' OR s.department = %(department)s)
          AND v.state = 'published' AND v.effective_on <= %(today)s
          AND (v.expires_on IS NULL OR v.expires_on >= %(today)s)
          AND %(role)s = ANY(v.audience_roles)
          AND (v.department = '' OR v.department = %(department)s)
          AND (v.position = '' OR v.position = %(position)s)
"""


def allowed_ids(db, scope, ids, *, lock=False):
    if not ids:
        return set()
    query = "SELECT v.id " + VISIBLE_VERSION_SQL + " AND v.id = ANY(%(ids)s) ORDER BY v.id"
    if lock:
        query += " FOR SHARE OF v,s"
    return {r[0] for r in db.execute(query, dict(scope, today=today(), ids=list(ids))).fetchall()}


def authorized_candidates(db, scope, ids):
    """Candidate versions the caller may read, with the body the Agent needs.

    Called for a bounded candidate list returned by the Dify retrieval tool. The
    platform applies the same visibility rule as every citation check
    (``VISIBLE_VERSION_SQL``): published, in effect, source active, audience,
    department and position. Returns at most ``MAX_CANDIDATES`` rows.
    """
    ids = sorted({int(i) for i in ids if isinstance(i, int) or isinstance(i, str) and i.isdigit()})[:MAX_CANDIDATES]
    if not ids:
        return []
    query = """
        SELECT v.id, v.title, v.category, v.keywords, v.search_summary, v.publisher, v.audience,
               v.version, v.effective_on, v.expires_on, v.body
    """ + VISIBLE_VERSION_SQL + " AND v.id = ANY(%(ids)s) ORDER BY v.id"
    cursor = db.execute(query, dict(scope, today=today(), ids=ids))
    columns = [column.name for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def materials(db, scope, *, category="", document="", search="", version_id=0, version_ids=None):
    rows = db.execute("""
        SELECT v.id, v.document, v.title, v.category, v.keywords, v.publisher, v.audience,
               v.version, v.effective_on, v.expires_on,
               CASE WHEN a.version_id IS NOT NULL THEN '/api/citations/' || v.id
                    ELSE COALESCE(NULLIF(v.original_url, ''), '/api/citations/' || v.id) END AS original_url,
               v.official_url,
               v.body, v.activity_at, v.activity_end_at, v.location, s.name AS source
    """ + VISIBLE_VERSION_SQL + """
          AND (%(category)s = '' OR v.category = %(category)s)
          AND (%(document)s = '' OR v.document = %(document)s)
          AND (%(version_id)s = 0 OR v.id = %(version_id)s)
          AND (%(ids)s::bigint[] IS NULL OR v.id = ANY(%(ids)s::bigint[]))
          AND (%(search)s = '' OR strpos(lower(concat_ws(' ', v.title, v.publisher,
               array_to_string(v.keywords, ' '))), lower(%(search)s)) > 0)
        ORDER BY v.effective_on DESC, v.id DESC
    """, dict(scope, today=today(), category=category, document=document, search=search, version_id=version_id, ids=version_ids))
    columns = [column.name for column in rows.description]
    return [dict(zip(columns, row)) for row in rows]


def official_entry_url(row):
    """Link to a fresh permission/version check instead of a cached external URL."""
    return f"/api/citations/{row['id']}/official" if row.get("official_url") else None


def source_metadata(row):
    result = {key: row[key] for key in (
        "document", "title", "publisher", "audience", "version", "effective_on",
        "original_url", "official_url", "source",
    )}
    return dict(result, citation_url=f"/api/citations/{row['id']}",
                service_guide=row["category"] == "办事指引",
                official_entry_url=official_entry_url(row))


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
