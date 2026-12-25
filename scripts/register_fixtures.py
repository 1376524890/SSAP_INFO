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
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from campus.operations import Material, Source, audit, publish, register, stage  # noqa: E402
from identity import connect  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "dify" / "knowledge" / "fixtures"
SOURCE_KEY = "dify-fixtures"
PREFIX = {"policy": "政策", "service": "办事指引", "activity": "活动", "career": "就业实习", "staff": "工作资料",
          "teacher-policy": "政策"}
TITLES = {
    "policy-leave": "学生请假管理办法", "policy-leave-supplement-conflict": "本科生请假审批补充规定（口径冲突样本）",
    "policy-scholarship": "奖学金评定办法", "service-internship-certificate": "实习证明办理指引",
    "service-student-id": "学生证补办指引", "activity-jobfair": "秋季校园宣讲会安排", "activity-volunteer": "迎新志愿者招募",
    "career-agreement": "就业协议签订与解约流程", "career-summer-internship": "暑期实习项目申报",
    "staff-counselor-talk": "辅导员谈心谈话工作规范", "staff-emergency-handbook": "学生突发事件应急手册",
    "staff-funding-report": "资助工作月报表模板",
    "teacher-policy": "教师岗位政策与办事口径",
}
KEYWORDS = {
    "policy": ["请假", "奖学金", "政策", "审批"], "service": ["办理", "材料", "证明", "补办", "办事指引"],
    "activity": ["活动", "宣讲会", "报名", "志愿者", "讲座"], "career": ["就业", "实习", "协议", "签约", "宣讲"],
    "staff": ["辅导员", "应急", "报表", "工作规范", "工作资料"],
    "teacher-policy": ["教师政策", "教师请假", "调课", "人事系统", "教务办公室"],
}
# Retrieval enrichment for the synthetic corpus, mirroring what the information Agent
# proposes and a reviewer approves for a real document. Every statement is supported by
# the fixture body; nothing is invented beyond it.
ENRICHMENT = {
    "policy-leave": {
        "search_summary": "本办法说明演示大学学生请假的适用情形、请假天数、审批层级和所需材料，面向在校本科生，"
                          "可回答什么情况可以请假、请几天、找谁审批、要交什么证明。",
        "aliases": ["请假规定", "请假审批"], "entities": [{"type": "department", "value": "辅导员"}],
    },
    "policy-leave-supplement-conflict": {
        "search_summary": "本补充规定对本科生请假三天以上的审批部门作出与主办法不同的口径说明，适用于口径冲突测试，"
                          "可回答请假超过三天由哪个部门审批。",
        "aliases": ["请假补充规定"], "entities": [{"type": "department", "value": "学生工作办公室"}],
    },
    "policy-scholarship": {
        "search_summary": "本办法说明演示大学奖学金的评定对象、评定条件、评定流程和公示时限，面向在校本科生，"
                          "可回答奖学金怎么评、需要什么条件、什么时候公示。",
        "aliases": ["奖学金政策"], "entities": [{"type": "material", "value": "评定申请表"}],
    },
    "service-internship-certificate": {
        "search_summary": "本指引说明在校学生开具实习证明的适用对象、所需材料、办理步骤、办理地点与办理时限，"
                          "面向参加校外实习的学生，可回答实习证明怎么开、要交什么材料、去哪里领取、多久办好。",
        "aliases": ["实习证明", "开实习证明", "实习盖章"],
        "entities": [{"type": "material", "value": "实习证明申请表"}, {"type": "material", "value": "实习单位确认单"},
                     {"type": "location", "value": "学院办公室"}],
    },
    "service-student-id": {
        "search_summary": "本指引说明学生证遗失后的补办条件、所需材料、办理步骤和领取时限，面向在校学生，"
                          "可回答学生证丢了怎么补办、要带什么、多久能取。",
        "aliases": ["学生证挂失", "补办学生证"], "entities": [{"type": "material", "value": "一寸照片"}],
    },
    "activity-jobfair": {
        "search_summary": "本通知公布演示大学秋季校园宣讲会的场次、时间、地点、面向对象和报名方式，"
                          "可回答周五宣讲会在哪、什么时候开、是否需要报名、哪些年级可以参加。",
        "aliases": ["校园宣讲会", "招聘宣讲会", "秋季宣讲"],
        "entities": [{"type": "location", "value": "信息楼 101"}, {"type": "location", "value": "图书馆 B1"},
                     {"type": "company", "value": "演示科技"}],
    },
    "activity-volunteer": {
        "search_summary": "本通知说明迎新志愿者招募的名额、报名方式、服务时间和面向对象，"
                          "可回答迎新志愿者怎么报名、还能不能报、要做什么。",
        "aliases": ["迎新志愿者", "志愿者报名"], "entities": [{"type": "activity", "value": "迎新"}],
    },
    "career-agreement": {
        "search_summary": "本流程说明就业协议的签订步骤、解约条件和所需材料，面向应届毕业生，"
                          "可回答三方协议怎么签、签了怎么解约、解约要什么材料。",
        "aliases": ["三方协议", "就业协议", "解约流程"], "entities": [{"type": "material", "value": "解约函"}],
    },
    "career-summer-internship": {
        "search_summary": "本通知说明暑期实习项目的申请条件、申请时间、所需材料和选拔方式，面向在校本科生，"
                          "可回答暑期实习怎么申请、什么时候截止、有什么条件。",
        "aliases": ["暑期实习", "暑期实习补贴"], "entities": [{"type": "activity", "value": "暑期实习项目"}],
    },
    "staff-counselor-talk": {
        "search_summary": "本规范说明辅导员谈心谈话的工作要求、记录方式、录入时限和保密注意事项，面向辅导员，"
                          "可回答谈心谈话记录怎么写、多久录入、哪些内容不能记录。",
        "aliases": ["谈心谈话规范"], "entities": [{"type": "department", "value": "辅导员"}],
    },
    "staff-emergency-handbook": {
        "search_summary": "本手册说明学生突发事件的处理流程、上报时限、联络顺序和善后要求，面向学工教师，"
                          "可回答突发事件怎么处理、多久上报、先联系谁。",
        "aliases": ["应急手册", "突发事件处理"], "entities": [{"type": "department", "value": "学工办公室"}],
    },
    "staff-funding-report": {
        "search_summary": "本模板说明资助工作月报的填报口径、统计范围、报送时间和审核要求，面向辅导员，"
                          "可回答资助月报怎么填、按什么口径统计、什么时候报送。",
        "aliases": ["资助月报", "月报表"], "entities": [{"type": "material", "value": "月报表模板"}],
    },
    "teacher-policy": {
        "search_summary": "本说明面向在岗教师与辅导员，说明教师请假、外出、调课的申请流程、审批部门、办理时限和"
                          "教师办事入口，可回答教师怎么请假、调课找谁审批、人事和教务分别办什么。",
        "aliases": ["教师政策", "教师请假", "调课审批"],
        "entities": [{"type": "department", "value": "演示人事处"}, {"type": "department", "value": "演示教务办公室"}],
    },
}


def material_for(path):
    stem = path.stem
    category_key, _, name = stem.partition("-")
    category = PREFIX[category_key]
    body = path.read_text(encoding="utf-8")
    title = "演示｜" + TITLES.get(stem, name) + "（合成测试资料）"
    teacher = category_key in ("staff", "teacher-policy")
    # The date is pinned so that staging the same v1 on a later day still compares equal;
    # otherwise every start after the registration day fails with "同一版本的内容已变化".
    effective = date(2026, 11, 9)
    extra = ENRICHMENT.get(stem, {})
    keywords = sorted(set(KEYWORDS[category_key]) | set(extra.get("aliases", [])))
    return Material(
        document="fixture-" + stem.replace("_", "-"), source=SOURCE_KEY, version="v2", title=title, category=category,
        keywords=keywords, publisher="虚构信息学院（测试）", audience="仅测试环境",
        department="信息学院", audience_roles=["teacher"] if teacher else ["student"],
        position="辅导员" if teacher else "",
        original_url="https://example.invalid/ssap/fixtures/" + path.name,
        body=body, effective_on=effective,
        activity_at=datetime(effective.year, effective.month, effective.day, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai")) if category == "活动" else None,
        location="演示大学活动中心" if category == "活动" else None,
        search_summary=extra.get("search_summary", ""), aliases=extra.get("aliases", []),
        entities=extra.get("entities", []), extraction_confidence="high" if extra else "",
    )


def ensure_source(db):
    if not db.execute("SELECT 1 FROM campus_sources WHERE key=%s", (SOURCE_KEY,)).fetchone():
        register(db, Source(key=SOURCE_KEY, name="智绘学工 Dify 联调合成语料", kind="人工补充",
                            owner="智绘学工测试", homepage="https://example.invalid/ssap/fixtures",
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
    import campus.dify as campus_dify
    knowledge = campus_dify.configuration()
    with connect() as db:
        rows = db.execute("""
            SELECT i.version_id, i.marker, i.document_id, v.category, i.dataset_id FROM campus_dify_index i
            JOIN campus_versions v ON v.id = i.version_id WHERE i.ready AND i.document_id IS NOT NULL
        """).fetchall()
    for version_id, marker, document_id, category, dataset in rows:
        if not knowledge.manages(category) or dataset != knowledge.dataset_for(category):
            continue
        knowledge.set_marker(document_id, marker, dataset=knowledge.dataset_for(category), version_id=version_id)
        print(f"version {version_id} ({category}) -> ssap_version_id={version_id}")


SMOKE_FIXTURES = ("service-internship-certificate", "activity-jobfair")


def prepare_student_smoke():
    """Make the two smoke fixtures published, indexed and downloadable, then return their ids."""
    if os.getenv("SSAP_STUDENT_DEPLOYMENT") != "1":
        raise SystemExit("请在自动部署的测试环境运行合成资料验收。")
    import campus.dify as campus_dify
    knowledge = campus_dify.configuration()
    versions = []
    with connect() as db:
        ensure_source(db)
        department = os.environ["SSAP_SMOKE_DEPARTMENT"]
        for stem in SMOKE_FIXTURES:
            path = FIXTURES / (stem + ".md")
            body = path.read_bytes()
            # One published version per document (campus_one_published_version): the smoke test
            # uses the same v1 row the rest of the corpus uses instead of racing it with a
            # smoke-only version. The attachment makes the citation downloadable.
            material = material_for(path)
            stage(db, material)
            version_id, state = db.execute("SELECT id, state FROM campus_versions WHERE document=%s AND version=%s",
                                           (material.document, material.version)).fetchone()
            # The citation is served from the attachment through campus_attachments; the row
            # keeps its registered original_url so re-staging stays idempotent.
            db.execute("""
                INSERT INTO campus_attachments(version_id, filename, content) VALUES (%s,%s,%s)
                ON CONFLICT (version_id) DO UPDATE SET content = EXCLUDED.content
            """, (version_id, path.name, body))
            if state == "pending":
                publish(db, material.document, material.version, "student-deployment")
            versions.append(version_id)
        # The corpus is department-scoped; the smoke question must find these two versions.
        db.execute("""
            UPDATE campus_versions SET department=%s
            WHERE id = ANY(%s) AND department <> %s
        """, (department, versions, department))
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        with connect() as db:
            indexed = db.execute("""
                SELECT count(DISTINCT v.id) FROM campus_versions v
                JOIN campus_dify_index i ON i.version_id=v.id
                WHERE v.id=ANY(%s) AND v.state='published' AND i.ready AND i.dataset_id=%s
            """, (versions, knowledge.dataset_for("活动"))).fetchone()[0]
            if indexed == len(versions):
                print(db.execute("SELECT COALESCE(max(id), 0) FROM campus_audit").fetchone()[0])
                return
        time.sleep(3)
    raise SystemExit("学生合成资料未在 300 秒内完成索引与发布。请检查 embedding、rerank 和索引日志。")


def verify_student_audit(after):
    with connect() as db:
        rows = db.execute("""
            SELECT a.target::jsonb FROM campus_audit a JOIN ssap_demo u ON a.operator=u.id::text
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
