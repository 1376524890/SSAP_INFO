"""Authorization and approved knowledge queries shared by both portals."""
from datetime import datetime
from pathlib import Path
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
        SELECT ca.department, ca.position, ca.insights FROM accounts a
        JOIN campus_access ca ON a.id = ca.account_id WHERE a.login = %s
    """, (user["login"],)).fetchone()
    result = dict(user, department="", position="", insights=False)
    if access:
        result.update(zip(("department", "position", "insights"), access))
    if insights and (user["role"] != "teacher" or not result["insights"] or not result["department"]):
        raise HTTPException(403, "当前账号没有研判数据权限")
    return result


def materials(db, scope, *, category="", document="", search="", version_id=0):
    rows = db.execute("""
        SELECT v.id, v.document, v.title, v.category, v.keywords, v.publisher, v.audience,
               v.version, v.effective_on, v.expires_on, v.original_url, v.official_url,
               v.body, v.activity_at, v.activity_end_at, v.location, s.name AS source
        FROM campus_versions v JOIN campus_documents d ON v.document = d.key
        JOIN campus_sources s ON d.source = s.key
        WHERE s.active AND (s.department = '' OR s.department = %(department)s)
          AND v.state = 'published' AND v.effective_on <= %(today)s
          AND (v.expires_on IS NULL OR v.expires_on >= %(today)s)
          AND %(role)s = ANY(v.audience_roles)
          AND (v.department = '' OR v.department = %(department)s)
          AND (v.position = '' OR v.position = %(position)s)
          AND (%(category)s = '' OR v.category = %(category)s)
          AND (%(document)s = '' OR v.document = %(document)s)
          AND (%(version_id)s = 0 OR v.id = %(version_id)s)
          AND (%(search)s = '' OR strpos(lower(concat_ws(' ', v.title, v.publisher,
               array_to_string(v.keywords, ' '))), lower(%(search)s)) > 0)
        ORDER BY v.effective_on DESC, v.id DESC
    """, dict(scope, today=today(), category=category, document=document, search=search, version_id=version_id))
    columns = [column.name for column in rows.description]
    return [dict(zip(columns, row)) for row in rows]


def source_metadata(row):
    result = {key: row[key] for key in (
        "document", "title", "publisher", "audience", "version", "effective_on",
        "original_url", "official_url", "source",
    )}
    return dict(result, citation_url=f"/api/citations/{row['id']}")


def classify(question):
    return next((topic for topic, keywords in TOPICS.items()
                 if any(word in question for word in keywords)), "其他议题")


def evidence(rows, question):
    ranked = []
    for row in rows:
        if row["category"] == "官方入口":
            continue
        terms = [row["title"], *row["keywords"]]
        score = sum(len(term) for term in set(terms) if term.casefold() in question.casefold())
        if score:
            ranked.append((score, row))
    ranked.sort(key=lambda entry: entry[0], reverse=True)
    return [row for _, row in ranked[:4]]
