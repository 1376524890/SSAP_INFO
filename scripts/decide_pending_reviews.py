"""Decide pending review tickets in bulk through the regular approval path.

One directory collection of a site fills the review queue with the whole site: department
introductions, staff profiles, book lists. The teacher asked to approve what the site
publishes for its students and teachers (notices, policies, news, recruitment) and close
the rest without filing it. This is a one-off operator script for such a queue; it goes
through ``material_review.decide`` so versions, originals, audit rows and index requests
are written exactly as they are from the review page.

Usage (inside the app container)::

    python scripts/decide_pending_reviews.py                   # print the plan, change nothing
    python scripts/decide_pending_reviews.py --apply --account teacher01
    python scripts/decide_pending_reviews.py --apply --account teacher01 --only-ids 44,63
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import campus_material_review as review  # noqa: E402
from identity import connect  # noqa: E402

# A date no page carries: the version is in effect from the start and has no expiry.
LONG_EFFECTIVE = "0001-01-01"

# Directories of ie.cufe.edu.cn that are about the institution rather than for its readers.
EDGE_PATH = re.compile(r"^/(zzjg1|rcpy11|xygk|djgz|jxky|English|szdw12)")
# Columns under /info/ that hold staff profiles and publications.
EDGE_COLUMN = re.compile(r"^/info/(1387|1388|1389|1427|1428|1299|1301|1489|1471|1475|1477|1302|1303|1304)/")
PERSON = re.compile(r"^[一-龥·]{2,4}$")
PUBLICATION = re.compile(r"^[《〈].*[》〉]$")


# Notices the Agent left as 工作资料, which the platform restricts to teachers. A notice or a
# news report for students belongs to a student-visible category.
RECATEGORIZE = {"蓝桥杯": "办事指引", "开题答辩": "办事指引", "招聘会": "就业实习", "党建": "新闻", "讲座": "新闻"}


def classify(path, title, category):
    """core: the site speaks to students and teachers. edge: it describes itself. None: ask."""
    if not path:
        # An earlier run of a page whose web_pages row now points at a later ticket. The later
        # ticket has been decided; this one only repeats it.
        return "edge"
    if EDGE_PATH.search(path) or EDGE_COLUMN.search(path):
        return "edge"
    if not re.search(r"^/info/\d+/", path):
        return None
    if PERSON.match(title) or PUBLICATION.match(title) or len(title) < 6:
        return "edge"
    return "core"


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
        kind = classify(path, material["title"], category)
        if kind == "core" and category == "工作资料":
            category = next((fix for word, fix in RECATEGORIZE.items() if word in material["title"]), category)
        # One article is often published under several columns with different URLs and therefore
        # different document keys. File it once, under the lowest ticket id.
        repeated = kind == "core" and material["title"] in seen
        seen.add(material["title"])
        item = {"id": ticket_id, "document": document, "title": material["title"], "category": category,
                "path": path, "kind": kind, "extraction_ok": extraction_ok, "revision": revision,
                "effective_on": issued or issued_from_body(material["body"]) or LONG_EFFECTIVE,
                "duplicate": repeated}
        items.append(item)
    return items


def decide(db, account, item, knowledge):
    if item["kind"] == "core" and not item["duplicate"]:
        decision = review.Decision(
            expected_revision=item["revision"], decision="approved", publication_mode="immediate",
            reviewer_note="整站采集批量审核：属于面向师生的通知、政策或新闻，予以通过。",
            confirm_incomplete=True, effective_on=item["effective_on"],
            category=item["category"], audience="all",
        )
    else:
        reason = ("同一稿件已在其他栏目通过" if item["duplicate"] else
                  "非面向师生的核心内容（机构、人员、专业或书目介绍），暂不收录")
        decision = review.Decision(
            expected_revision=item["revision"], decision="rejected",
            reviewer_note=f"整站采集批量审核：{reason}。",
        )
    return review.decide(db, account, item["id"], decision, knowledge)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the decisions; default only prints the plan")
    parser.add_argument("--account", default="teacher01", help="login of the reviewing teacher")
    parser.add_argument("--only-ids", default="", help="comma-separated ticket ids to decide; others are listed only")
    parser.add_argument("--knowledge", action="store_true", help="load the Dify knowledge configuration (indexes on approval)")
    args = parser.parse_args()
    only = {int(part) for part in args.only_ids.split(",") if part.strip()}
    knowledge = None
    if args.knowledge:
        import campus_dify
        knowledge = campus_dify.configuration()
    with connect() as db:
        account = db.execute("SELECT id FROM accounts WHERE login=%s AND active", (args.account,)).fetchone()
        if not account:
            raise SystemExit(f"账号 {args.account} 不存在或已停用")
        review.grants(db, account[0])
        items = plan(db)
        for item in items:
            if only and item["id"] not in only:
                continue
            print(f"{item['id']:>4} {item['kind'] or 'ask':<5} {'dup' if item['duplicate'] else '   '} "
                  f"{item['category']:<6} {item['effective_on']} {item['path']}  {item['title'][:40]}")
        counts = {}
        for item in items:
            if not only or item["id"] in only:
                counts[item["kind"] or "ask"] = counts.get(item["kind"] or "ask", 0) + 1
        print("计划：", counts)
        if not args.apply:
            print("未写入。加 --apply 执行。")
            return
        done = {"approved": 0, "rejected": 0, "failed": 0}
        for item in items:
            if only and item["id"] not in only:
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
