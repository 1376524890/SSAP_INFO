"""Register the synthetic knowledge fixtures as platform versions and publish them.

Each ``dify/knowledge/fixtures/<category>-<name>.md`` becomes a ``campus_versions``
row (pending) under the ``dify-fixtures`` source, then is published so that
``campus_indexing`` indexes it into its Dify knowledge base with the platform
``ssap_version`` marker. The marker is what the student/teacher Agents return
as ``version_id`` and what FastAPI re-checks before showing a citation.

Usage (inside the app container or with DATABASE_URL set)::

    python scripts/register_fixtures.py            # register + publish
    python scripts/register_fixtures.py --status   # list versions and index state
"""
import argparse
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from campus_operations import Material, Source, audit, publish, register, stage  # noqa: E402
from identity import connect  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "dify" / "knowledge" / "fixtures"
SOURCE_KEY = "dify-fixtures"
PREFIX = {"policy": "政策", "service": "办事指引", "activity": "活动", "career": "就业实习", "staff": "工作资料"}
TITLES = {
    "policy-leave": "学生请假管理办法", "policy-leave-supplement-conflict": "本科生请假审批补充规定（口径冲突样本）",
    "policy-scholarship": "奖学金评定办法", "service-internship-certificate": "实习证明办理指引",
    "service-student-id": "学生证补办指引", "activity-jobfair": "秋季校园宣讲会安排", "activity-volunteer": "迎新志愿者招募",
    "career-agreement": "就业协议签订与解约流程", "career-summer-internship": "暑期实习项目申报",
    "staff-counselor-talk": "辅导员谈心谈话工作规范", "staff-emergency-handbook": "学生突发事件应急手册",
    "staff-funding-report": "资助工作月报表模板",
}
KEYWORDS = {
    "policy": ["请假", "奖学金", "政策", "审批"], "service": ["办理", "材料", "证明", "补办", "办事指引"],
    "activity": ["活动", "宣讲会", "报名", "志愿者", "讲座"], "career": ["就业", "实习", "协议", "签约", "宣讲"],
    "staff": ["辅导员", "应急", "报表", "工作规范", "工作资料"],
}


def material_for(path):
    stem = path.stem
    category_key, _, name = stem.partition("-")
    category = PREFIX[category_key]
    body = path.read_text(encoding="utf-8")
    title = "演示｜" + TITLES.get(stem, name) + "（合成测试资料）"
    teacher = category_key == "staff"
    # A fixed recent effective date keeps every version valid for both weekly and monthly windows.
    effective = date.today() - timedelta(days=30)
    return Material(
        document="fixture-" + stem.replace("_", "-"), source=SOURCE_KEY, version="v1", title=title, category=category,
        keywords=KEYWORDS[category_key], publisher="虚构信息学院（测试）", audience="仅测试环境",
        department="信息学院", audience_roles=["teacher"] if teacher else ["student"],
        position="辅导员" if teacher else "",
        original_url="https://example.invalid/ssap/fixtures/" + path.name,
        body=body, effective_on=effective,
        activity_at=datetime(effective.year, effective.month, effective.day, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai")) if category == "活动" else None,
        location="演示大学活动中心" if category == "活动" else None,
    )


def ensure_source(db):
    if not db.execute("SELECT 1 FROM campus_sources WHERE key=%s", (SOURCE_KEY,)).fetchone():
        register(db, Source(key=SOURCE_KEY, name="智汇学工 Dify 联调合成语料", kind="人工补充",
                            owner="智汇学工测试", homepage="https://example.invalid/ssap/fixtures",
                            department="信息学院", cadence="按联调需要更新"))


def run(publish_it=True):
    with connect() as db:
        ensure_source(db)
        created = 0
        for path in sorted(FIXTURES.glob("*.md")):
            data = material_for(path)
            if stage(db, data):
                created += 1
                audit(db, "stage", f"{data.document}:{data.version}", "register_fixtures")
            if publish_it:
                row = db.execute("SELECT id, state FROM campus_versions WHERE document=%s AND version=%s",
                                 (data.document, data.version)).fetchone()
                if row and row[1] == "pending":
                    publish(db, data.document, data.version, "register_fixtures")
        print(f"fixtures: {created} newly staged; published={publish_it}")


def status():
    with connect() as db:
        rows = db.execute("""
            SELECT v.id, v.document, v.category, v.state, v.audience_roles, i.dataset_id, i.ready, i.document_id IS NOT NULL, i.last_error
            FROM campus_versions v LEFT JOIN campus_dify_index i ON i.version_id = v.id
            WHERE v.document LIKE 'fixture-%' ORDER BY v.id
        """).fetchall()
        for row in rows:
            print(row)
        print(f"{len(rows)} fixture versions")


def backfill_version_metadata():
    """One-off: add ssap_version_id to already-indexed documents (added after the first indexing pass)."""
    import campus_dify
    knowledge = campus_dify.configuration()
    with connect() as db:
        rows = db.execute("""
            SELECT i.version_id, i.marker, i.document_id, v.category FROM campus_dify_index i
            JOIN campus_versions v ON v.id = i.version_id WHERE i.ready AND i.document_id IS NOT NULL
        """).fetchall()
    for version_id, marker, document_id, category in rows:
        knowledge.set_marker(document_id, marker, dataset=knowledge.dataset_for(category), version_id=version_id)
        print(f"version {version_id} ({category}) -> ssap_version_id={version_id}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--no-publish", action="store_true")
    parser.add_argument("--backfill-metadata", action="store_true")
    args = parser.parse_args()
    if args.backfill_metadata:
        backfill_version_metadata()
    else:
        status() if args.status else run(publish_it=not args.no_publish)
