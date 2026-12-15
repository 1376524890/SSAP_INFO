"""Approve the review tickets the information Agent suggested, keeping a point to return to.

A directory collection of a site fills the review queue with the whole site. The Agent says for
every page whether it is worth filing, and the platform now approves a collected page it judged
worth filing as the page is filed (campus_material_review.approve_automatically). Tickets filed
before that — or while it was switched off — are approved here, through the same function and so
through the same approval path as the review page.

Nobody reads these pages, so ``apply`` first records a knowledge checkpoint: every version the
libraries hold at that moment. ``restore`` takes the libraries back to one by undoing the automatic
approvals it did not contain. What people approved, edited or withdrew since is not touched.

Usage (inside the app container)::

    python scripts/auto_approve_reviews.py reclassify            # pages the category rule now files as 工作资料
    python scripts/auto_approve_reviews.py reclassify --apply
    python scripts/auto_approve_reviews.py plan                  # what apply would do; changes nothing
    python scripts/auto_approve_reviews.py apply --account teacher01
    python scripts/auto_approve_reviews.py checkpoints           # checkpoints, and what was approved since
    python scripts/auto_approve_reviews.py restore 3             # what rolling back to checkpoint 3 does
    python scripts/auto_approve_reviews.py restore 3 --apply --operator actual-operator

``apply`` refuses while pages the category rule calls work information still wait under another
category: approving them would publish them where students search.
"""
import argparse
import logging
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import campus_checkpoints  # noqa: E402
import campus_dify  # noqa: E402
import campus_material_review as review  # noqa: E402
from identity import connect  # noqa: E402

APPROVED, HELD = "自动通过", "保留待审"
CAMPUS = ZoneInfo("Asia/Shanghai")


def stamp(moment):
    return moment.astimezone(CAMPUS).strftime("%Y-%m-%d %H:%M")


def describe(db, ticket_id):
    return db.execute("""
        SELECT material->>'category', material->>'audience', material->>'title' FROM material_review_tickets
        WHERE id=%s
    """, (ticket_id,)).fetchone()


def chosen(db, args):
    only = {int(part) for part in args.only_ids.split(",") if part.strip()}
    for ticket_id, account in review.suggested(db, args.source):
        if not only or ticket_id in only:
            yield ticket_id, account


def reclassify(db, args):
    changed = review.reclassify_pending(db, args.source, apply=args.apply)
    db.commit()
    for item in changed:
        print(f"{item['id']:>4} {item['before']:<6} → 工作资料  {item['title'][:48]}")
    print(f"{'已归入工作资料' if args.apply else '计划归入工作资料'}：{len(changed)} 张")
    if changed and not args.apply:
        print("未写入。加 --apply 执行。")


def plan(db, args, config):
    counts = {}
    for ticket_id, account in chosen(db, args):
        category, audience, title = describe(db, ticket_id)
        verdict = HELD if account is None else review.approve_automatically(db, ticket_id, account, config, dry=True)
        reason = "找不到提交人" if account is None else verdict if isinstance(verdict, str) else None
        counts[reason or APPROVED] = counts.get(reason or APPROVED, 0) + 1
        print(f"{ticket_id:>4} {HELD if reason else APPROVED}  {category} · {audience}  {title[:44]}"
              + (f"   ← {reason}" if reason else ""))
    db.rollback()
    print("计划：", counts)


def apply(db, args, config):
    waiting = review.reclassify_pending(db, args.source)
    if waiting:
        raise SystemExit(f"有 {len(waiting)} 张采购、招标或人事类工单还归在其他类别，先执行 reclassify --apply。")
    tickets = list(chosen(db, args))
    if not tickets:
        print("没有建议通过的待审工单。")
        return
    account = db.execute("SELECT id FROM accounts WHERE login=%s AND active", (args.account,)).fetchone()
    if not account:
        raise SystemExit(f"账号 {args.account} 不存在或已停用")
    checkpoint = campus_checkpoints.create(
        db, account[0], args.name or f"自动通过 {len(tickets)} 张工单前", args.note)
    db.commit()
    held = campus_checkpoints.get(db, checkpoint)
    print(f"已记录知识库回滚点 #{checkpoint}「{held[1]}」：知识库现有 {len(held[4])} 个版本")
    done = {APPROVED: 0, HELD: 0, "失败": 0}
    for ticket_id, submitter in tickets:
        if submitter is None:
            # Nobody is recorded as having filed it, so nobody can stand as its reviewer.
            done[HELD] += 1
            print(f"工单 {ticket_id} 保留待审：找不到提交人")
            continue
        try:
            verdict = review.approve_automatically(db, ticket_id, submitter, config)
            db.commit()
        except Exception as error:  # noqa: BLE001 - report and continue with the next ticket
            db.rollback()
            done["失败"] += 1
            print(f"工单 {ticket_id} 失败：{error}", file=sys.stderr)
            continue
        if verdict is True:
            done[APPROVED] += 1
        else:
            done[HELD] += 1
            print(f"工单 {ticket_id} 保留待审：{verdict if isinstance(verdict, str) else '已不在待审核中'}")
    print("结果：", done)
    print(f"回滚：python scripts/auto_approve_reviews.py restore {checkpoint} --apply --operator <执行人>")


def libraries(knowledge, checkpoint):
    """Each library's size in Dify beside what the checkpoint recorded."""
    for dataset, (recorded, live) in campus_checkpoints.libraries(knowledge, checkpoint).items():
        print(f"     知识库 {dataset[:8]}：回滚点 {recorded} 篇，当前 {live} 篇")


def checkpoints(db, config):
    rows = db.execute("""
        SELECT id, name, note, created_at, versions, counts FROM knowledge_checkpoints ORDER BY id
    """).fetchall()
    if not rows:
        print("还没有知识库回滚点。")
    for row in rows:
        pending = campus_checkpoints.automatic_since(db, row)
        live = sum(1 for ticket in pending if ticket[3] in ("published", "pending"))
        print(f"#{row[0]} {stamp(row[3])} 「{row[1]}」 {row[2][:50]}")
        print(f"     记录时 {len(row[4])} 个版本；此后自动通过 {len(pending)} 张，其中 {live} 张仍在知识库")
        difference = campus_checkpoints.compare(db, row)
        for (source, category, automatic), count in sorted(difference["added"].items()):
            print(f"     {'自动' if automatic else '人工'}新增 {count:>4}  {category} · {source}")
        for (source, category), count in sorted(difference["removed"].items()):
            print(f"     已不在库 {count:>4}  {category} · {source}")
        if config:
            libraries(config, row)


def restore(db, args, config):
    checkpoint = campus_checkpoints.get(db, args.checkpoint)
    only = {int(part) for part in args.only_ids.split(",") if part.strip()}
    tickets = [ticket for ticket in campus_checkpoints.automatic_since(db, checkpoint)
               if not only or ticket[0] in only]
    print(f"回滚点 #{checkpoint[0]}「{checkpoint[1]}」 {stamp(checkpoint[3])}，记录时 {len(checkpoint[4])} 个版本")
    for ticket_id, _, _, state, title, category, source in tickets:
        mark = "" if state in ("published", "pending") else "（已不在知识库）"
        print(f"{ticket_id:>4} {state:<9} {category} · {source}  {title[:44]}{mark}")
    if not args.apply:
        print(f"将撤回 {sum(1 for t in tickets if t[3] in ('published', 'pending'))} 张自动通过。未写入。加 --apply 执行。")
        return
    _, outcomes = campus_checkpoints.restore(db, config, args.checkpoint, args.operator, only=only or None)
    db.commit()
    undone = sum(1 for outcome in outcomes if outcome["undone"])
    print(f"已撤回 {undone} 张自动通过，工单回到待审核。")
    for outcome in outcomes:
        if not outcome["undone"]:
            print(f"工单 {outcome['id']} 未撤回：{outcome['reason']}")
    difference = campus_checkpoints.compare(db, checkpoint)
    print(f"知识库现有 {difference['current']} 个版本，回滚点记录 {difference['held']} 个，"
          f"回滚点之后新增 {sum(difference['added'].values())} 个（其中自动通过 "
          f"{sum(count for (_, _, automatic), count in difference['added'].items() if automatic)} 个）。")
    if config:
        libraries(config, checkpoint)


def main():
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("reclassify", "plan", "apply"):
        command = commands.add_parser(name)
        command.add_argument("--source", help="only tickets of this registered source")
        command.add_argument("--only-ids", default="", help="comma-separated ticket ids; others are left alone")
        if name != "plan":
            command.add_argument("--apply", action="store_true", help="write; default only prints the plan")
        if name == "apply":
            command.add_argument("--account", default="teacher01", help="login recorded as having taken the checkpoint")
            command.add_argument("--name", help="name of the checkpoint; default names the batch")
            command.add_argument("--note", default="", help="what the checkpoint is to protect, e.g. the site's address")
    commands.add_parser("checkpoints")
    command = commands.add_parser("restore")
    command.add_argument("checkpoint", type=int)
    command.add_argument("--only-ids", default="", help="comma-separated ticket ids; others are left alone")
    command.add_argument("--apply", action="store_true", help="roll back; default only prints the plan")
    command.add_argument("--operator", default="", help="执行人的校内审计标识")
    args = parser.parse_args()
    config = campus_dify.configuration()
    if args.command == "restore" and args.apply and not (config and args.operator):
        raise SystemExit("回滚需要 Dify 知识库配置（移除文档）和 --operator（审计标识）。")
    with connect() as db:
        {"reclassify": lambda: reclassify(db, args), "plan": lambda: plan(db, args, config),
         "apply": lambda: apply(db, args, config), "checkpoints": lambda: checkpoints(db, config),
         "restore": lambda: restore(db, args, config)}[args.command]()


if __name__ == "__main__":
    main()
