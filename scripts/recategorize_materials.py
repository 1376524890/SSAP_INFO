"""Move published material between categories, re-indexing it into the right library.

The information Agent's category rule was sharpened after a whole-site collection had been
filed: 学工数据 is what bears directly on a student's own business (policies, notices,
news, service guides, admissions and careers); 通用知识 is everything else the school
publishes about itself (department and programme introductions, staff and leader pages,
research projects, book lists, partner universities). The teacher asked for both to be
searchable by students, and for the second group to move.

A version's category decides which Dify library holds it (``manifest.yml`` datasets), so
moving it means changing ``campus_versions.category``. The indexer does the rest: it finds
the version's row in a library it no longer belongs to, removes the remote document and
the row, and registers the version in the new library on its next round. Nothing here
touches the other versions of the same document or their index requests.

Usage (inside the app container)::

    python scripts/recategorize_materials.py                      # print the plan, change nothing
    python scripts/recategorize_materials.py --apply --account teacher01
    python scripts/recategorize_materials.py --apply --only-ids 44,63
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import campus.dify as campus_dify  # noqa: E402
import campus.operations as operations  # noqa: E402
from campus.version_payload import CATEGORIES  # noqa: E402
from identity import connect  # noqa: E402

GENERAL = "通用知识"
# Pages of ie.cufe.edu.cn that describe the school and its people rather than a student's business.
GENERAL_PATH = re.compile(r"^/(zzjg1|xygk|djgz|szdw12|English|rcpy11/bkzy1|rcpy11/sbzy1|rcpy11/gjhz1|jxky/kyxm1)")
GENERAL_COLUMN = re.compile(r"^/info/(1387|1388|1389|1427|1428|1299|1301|1489|1471|1475|1477|1302|1303|1304)/")
PERSON = re.compile(r"^[一-龥·]{2,4}$")
PUBLICATION = re.compile(r"^[《〈].*[》〉]$")


def general_page(path, title):
    """Whether the page is about the school itself, for the general library."""
    return bool(path and (GENERAL_PATH.search(path) or GENERAL_COLUMN.search(path))
                or PERSON.match(title) or PUBLICATION.match(title))


def plan(db, category):
    rows = db.execute("""
        SELECT v.id, v.document, v.version, v.title, v.category, v.state,
               regexp_replace(coalesce(p.url, ''), '^https?://[^/]+', '')
        FROM campus_versions v JOIN campus_documents d ON d.key=v.document
        LEFT JOIN material_review_tickets t ON t.version_id=v.id
        LEFT JOIN web_pages p ON p.ticket=t.id
        WHERE v.category=%s AND d.source='web-ie-cufe-edu-cn' ORDER BY v.id
    """, (category,)).fetchall()
    items = []
    for version_id, document, version, title, current, state, path in rows:
        items.append({"id": version_id, "document": document, "version": version, "title": title,
                      "from": current, "state": state, "path": path,
                      "to": GENERAL if general_page(path, title) else None})
    return items


def move(db, account, item, knowledge):
    """Change the category; the indexer moves the document between libraries.

    ``campus.operations.cancel_publication`` is deliberately not used: it clears the index
    request of every version of the document, which would leave a pending version of the same
    material unindexed when it later takes effect. ``campus_indexing.synchronize`` removes a
    row whose library no longer matches the version's category together with its remote
    document, and ``next_job`` registers the version in the new library."""
    with db.transaction():
        db.execute("SELECT 1 FROM campus_documents WHERE key=%s FOR UPDATE", (item["document"],))
        db.execute("UPDATE campus_versions SET category=%s WHERE id=%s", (item["to"], item["id"]))
        db.execute("UPDATE campus_dify_index SET next_attempt=now() WHERE version_id=%s", (item["id"],))
        operations.audit(db, "recategorize",
                         f"{item['document']}:{item['version']}:{item['from']}→{item['to']}", str(account))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the moves; default only prints the plan")
    parser.add_argument("--account", default="teacher01", help="login of the teacher recorded on the index request")
    parser.add_argument("--from", dest="source", default="学工数据", help="category to move out of")
    parser.add_argument("--only-ids", default="", help="comma-separated version ids to move; others are listed only")
    args = parser.parse_args()
    if args.source not in CATEGORIES.values():
        raise SystemExit(f"未知类别 {args.source}")
    only = {int(part) for part in args.only_ids.split(",") if part.strip()}
    knowledge = campus_dify.configuration()
    if not knowledge or not knowledge.manages(GENERAL):
        raise SystemExit("通用知识库尚未部署：请先用 ./start.sh 发布 manifest 中的 general 知识库")
    with connect() as db:
        account = db.execute("SELECT id FROM ssap_staff WHERE login=%s AND active", (args.account,)).fetchone()
        if not account:
            raise SystemExit(f"账号 {args.account} 不存在或已停用")
        items = [item for item in plan(db, args.source) if not only or item["id"] in only]
        for item in items:
            print(f"{item['id']:>5} {item['state']:<9} {'→ ' + item['to'] if item['to'] else '留在' + item['from']:<8} "
                  f"{item['path'] or '-':<40} {item['title'][:40]}")
        moving = [item for item in items if item["to"]]
        print(f"计划：{len(moving)} 条移到{GENERAL}，{len(items) - len(moving)} 条留在{args.source}")
        if not args.apply:
            print("未写入。加 --apply 执行。")
            return
        done, failed = 0, 0
        for item in moving:
            try:
                move(db, account[0], item, knowledge)
                done += 1
            except Exception as error:  # noqa: BLE001 - report and continue with the next version
                db.rollback()
                failed += 1
                print(f"版本 {item['id']} 失败：{error}", file=sys.stderr)
        print(f"结果：移出 {done} 条，失败 {failed} 条；索引循环会随后把它们写进{GENERAL}库")


if __name__ == "__main__":
    main()
