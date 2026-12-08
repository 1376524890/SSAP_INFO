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
import os
import time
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


SMOKE_FIXTURES = ("service-internship-certificate", "activity-jobfair")


def prepare_student_smoke():
    """Stage and index reproducible attachments for the managed test deployment."""
    if os.getenv("SSAP_STUDENT_DEPLOYMENT") != "1":
        raise SystemExit("请在自动部署的测试环境运行合成资料验收。")
    from hashlib import sha256

    versions = []
    with connect() as db:
        ensure_source(db)
        for stem in SMOKE_FIXTURES:
            path = FIXTURES / (stem + ".md")
            body = path.read_bytes()
            material = material_for(path)
            department = os.environ["SSAP_SMOKE_DEPARTMENT"]
            version = "smoke-" + sha256(body + department.encode()).hexdigest()[:16]
            material = material.model_copy(update={
                "version": version, "original_url": None, "department": department,
                "effective_on": date(2025, 1, 1),
                "activity_at": (datetime(2025, 11, 14, 19, tzinfo=ZoneInfo("Asia/Shanghai"))
                                if stem.startswith("activity-") else None),
            })
            stage(db, material)
            version_id, state = db.execute("SELECT id, state FROM campus_versions WHERE document=%s AND version=%s",
                                           (material.document, version)).fetchone()
            db.execute("""
                INSERT INTO campus_attachments(version_id, filename, content) VALUES (%s,%s,%s)
                ON CONFLICT (version_id) DO NOTHING
            """, (version_id, path.name, body))
            if state == "pending" and not db.execute("""
                SELECT 1 FROM campus_dify_index WHERE version_id=%s AND requested_by IS NOT NULL
            """, (version_id,)).fetchone():
                publish(db, material.document, version, "student-deployment")
            versions.append(version_id)
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        with connect() as db:
            indexed = db.execute("""
                SELECT count(DISTINCT v.id) FROM campus_versions v
                JOIN campus_dify_index i ON i.version_id=v.id
                WHERE v.id=ANY(%s) AND v.state='published' AND i.ready
            """, (versions,)).fetchone()[0]
            if indexed == len(versions):
                print(db.execute("SELECT COALESCE(max(id), 0) FROM campus_audit").fetchone()[0])
                return
        time.sleep(3)
    raise SystemExit("学生合成资料未在 300 秒内完成索引与发布。请检查 embedding、rerank 和索引日志。")


def verify_student_audit(after):
    with connect() as db:
        rows = db.execute("""
            SELECT a.target::jsonb FROM campus_audit a JOIN accounts u ON a.operator=u.id::text
            WHERE a.id > %s AND a.action='dify_turn' AND u.login='student01' ORDER BY a.id
        """, (after,)).fetchall()
    if len(rows) != 1:
        raise SystemExit("无法唯一确认学生验收问答的审计记录。")
    record = rows[0][0]
    if not record["agent"] or not any(name.endswith("ssap_student_material_retrieval") for name in record["agent"].get("completed_tools", [])):
        raise SystemExit("学生验收没有取得实际 Agent 工具调用的审计证据。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--student-smoke", action="store_true")
    parser.add_argument("--verify-student-audit", type=int)
    parser.add_argument("--no-publish", action="store_true")
    parser.add_argument("--backfill-metadata", action="store_true")
    args = parser.parse_args()
    if args.student_smoke:
        prepare_student_smoke()
    elif args.verify_student_audit is not None:
        verify_student_audit(args.verify_student_audit)
    elif args.backfill_metadata:
        backfill_version_metadata()
    else:
        status() if args.status else run(publish_it=not args.no_publish)
