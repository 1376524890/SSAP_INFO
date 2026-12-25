"""Decide review tickets of a whole-site collection in bulk through the regular approval path.

One directory collection of a site fills the review queue with the whole site. What the site
publishes falls into three groups, and the platform's categories say which library each goes
to. ``学工数据`` is what bears directly on a student's own business: policies, notices, news,
service guides, admissions and careers. ``通用知识`` is everything else the school publishes
about itself — department and programme introductions, staff and leader pages, research
projects, book lists, partner universities — which a student may still look up. ``学生信息``
is a student's own record (roster, grades, awards), for teachers only, and is never the place
for a page about a teacher or an office. Only a page with no reader at all is declined.

This is a one-off operator script. It goes through ``material_review.decide`` so versions,
originals, audit rows and index requests are written exactly as they are from the review
page. ``--reopen`` puts back to pending the tickets an earlier bulk run declined, so a
corrected classification can be applied to them.

Usage (inside the app container)::

    python scripts/decide_pending_reviews.py                   # print the plan, change nothing
    python scripts/decide_pending_reviews.py --apply --account teacher01 --knowledge
    python scripts/decide_pending_reviews.py --reopen          # reopen earlier bulk declines first
    python scripts/decide_pending_reviews.py --apply --only-ids 44,63
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import campus.material_review as review  # noqa: E402
import campus.operations as operations  # noqa: E402
from identity import connect  # noqa: E402

# A date no page carries: the version is in effect from the start and has no expiry.
LONG_EFFECTIVE = "0001-01-01"
BULK_NOTE = "整站采集批量审核"
GENERAL = "通用知识"

# Pages of ie.cufe.edu.cn about the school itself: introductions, people, books, partners. They
# belong to 通用知识, the library of everything the school publishes that is not a student's own business.
GENERAL_PATH = re.compile(r"^/(zzjg1|xygk|djgz|szdw12|English|rcpy11/bkzy1|rcpy11/sbzy1|rcpy11/gjhz1|jxky/kyxm1)")
# Columns under /info/ that hold staff profiles, degree programmes and the faculty book list.
GENERAL_COLUMN = re.compile(r"^/info/(1387|1388|1389|1427|1428|1299|1301|1489|1471|1475|1477|1302|1303|1304)/")
PERSON = re.compile(r"^[一-龥·]{2,4}$")
PUBLICATION = re.compile(r"^[《〈].*[》〉]$")

# A notice the Agent left as 工作资料, which the platform keeps for teachers. A notice for
# students belongs in a category students can see.
RECATEGORIZE = {"蓝桥杯": "办事指引", "开题答辩": "办事指引", "招聘会": "就业实习", "党建": "新闻", "讲座": "新闻"}


def classify(path, title, category):
    """('core', category) to file, ('decline', None) to close, (None, category) to ask."""
    if not path:
        # An earlier run of a page whose web_pages row now points at a later ticket; that later
        # ticket has been decided, this one only repeats it.
        return "decline", None
    if GENERAL_PATH.search(path) or GENERAL_COLUMN.search(path) or PERSON.match(title) or PUBLICATION.match(title):
        return "core", GENERAL
    if not re.search(r"^/info/\d+/", path):
        return None, category
    if len(title) < 6:
        return "decline", None
    if category == "工作资料":
        return "core", next((fix for word, fix in RECATEGORIZE.items() if word in title), GENERAL)
    if category == "学生信息":
        # The Agent filed a page about a person or an office as a student record.
        return "core", GENERAL
    return "core", category


def issued_from_body(body):
    """The publishing date the crawler wrote into the body, if any."""
    match = re.search(r"发文日期：(\d{4}-\d{2}-\d{2})", body)
    return match[1] if match else None


def plan(db):
    rows = db.execute("""
        SELECT t.id, t.document, t.material, t.extraction_ok, t.revision, t.material->>'category',
               regexp_replace(coalesce(p.url, ''), '^https?://[^/]+', ''), p.issued
        FROM material_review_tickets t LEFT JOIN web_pages p ON p.ticket=t.id
        WHERE t.status='pending' ORDER BY t.id
    """).fetchall()
    items, seen = [], set()
    for ticket_id, document, material, extraction_ok, revision, category, path, issued in rows:
        kind, category = classify(path, material["title"], category)
        # One article is often published under several columns with different URLs and therefore
        # different document keys. File it once, under the lowest ticket id.
        repeated = kind == "core" and material["title"] in seen
        seen.add(material["title"])
        items.append({"id": ticket_id, "document": document, "title": material["title"], "category": category,
                      "path": path, "kind": "decline" if repeated else kind, "extraction_ok": extraction_ok,
                      "revision": revision,
                      "effective_on": issued or issued_from_body(material["body"]) or LONG_EFFECTIVE,
                      "duplicate": repeated})
    return items


def reopen(db):
    """Put tickets an earlier bulk run declined back to pending, with an audit row each."""
    rows = db.execute("""
        SELECT id, revision FROM material_review_tickets
        WHERE status='rejected' AND reviewer_note LIKE %s AND version_id IS NULL
    """, (BULK_NOTE + "%",)).fetchall()
    for ticket_id, _ in rows:
        db.execute("UPDATE material_review_tickets SET status='pending', revision=revision+1, "
                   "reviewed_at=NULL, reviewed_by=NULL, reviewer_relation=NULL WHERE id=%s", (ticket_id,))
        operations.audit(db, "material-review-reopen", str(ticket_id), BULK_NOTE)
    return len(rows)


def decide(db, account, item, knowledge):
    if item["kind"] == "core":
        decision = review.Decision(
            expected_revision=item["revision"], decision="approved", publication_mode="immediate",
            reviewer_note=f"{BULK_NOTE}：{item['why']}，归入{item['category']}。",
            confirm_incomplete=True, effective_on=item["effective_on"],
            category=item["category"], audience="all",
        )
    else:
        decision = review.Decision(
            expected_revision=item["revision"], decision="rejected",
            reviewer_note=f"{BULK_NOTE}：{item['why']}。",
        )
    return review.decide(db, account, item["id"], decision, knowledge)


def describe(item):
    if item["duplicate"]:
        return "同一稿件已在其他栏目通过"
    if item["kind"] == "core":
        return ("学院概况、机构、人员或书目，学校其他相关信息" if item["category"] == GENERAL
                else "与学生发展直接相关的通知、政策或新闻")
    return "重复或孤儿工单" if item["kind"] == "decline" else "需教师判断"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the decisions; default only prints the plan")
    parser.add_argument("--account", default="teacher01", help="login of the reviewing teacher")
    parser.add_argument("--only-ids", default="", help="comma-separated ticket ids to decide; others are listed only")
    parser.add_argument("--knowledge", action="store_true", help="load the Dify knowledge configuration (indexes on approval)")
    parser.add_argument("--reopen", action="store_true", help="put earlier bulk declines back to pending before planning")
    args = parser.parse_args()
    only = {int(part) for part in args.only_ids.split(",") if part.strip()}
    knowledge = None
    if args.knowledge:
        import campus.dify as campus_dify
        knowledge = campus_dify.configuration()
    with connect() as db:
        account = db.execute("SELECT id FROM ssap_staff WHERE login=%s AND active", (args.account,)).fetchone()
        if not account:
            raise SystemExit(f"账号 {args.account} 不存在或已停用")
        review.grants(db, account[0])
        if args.reopen:
            count = reopen(db)
            db.commit()
            print(f"已将 {count} 条批量拒绝的工单恢复为待审核")
        items = plan(db)
        for item in items:
            item["why"] = describe(item)
        chosen = [item for item in items if not only or item["id"] in only]
        for item in chosen:
            print(f"{item['id']:>4} {item['kind'] or 'ask':<7} {'dup' if item['duplicate'] else '   '} "
                  f"{str(item['category']):<6} {item['effective_on']} {item['path']}  {item['title'][:40]}")
        counts = {}
        for item in chosen:
            key = item["kind"] or "ask"
            counts[key] = counts.get(key, 0) + 1
        print("计划：", counts)
        if not args.apply:
            print("未写入。加 --apply 执行。")
            return
        done = {"approved": 0, "rejected": 0, "failed": 0}
        for item in chosen:
            if not item["kind"]:
                continue
            try:
                result = decide(db, account[0], item, knowledge)
                done[result["status"]] += 1
                db.commit()
            except Exception as error:  # noqa: BLE001 - report and continue with the next ticket
                db.rollback()
                done["failed"] += 1
                print(f"工单 {item['id']} 失败：{error}", file=sys.stderr)
        print("结果：", done)


if __name__ == "__main__":
    main()
