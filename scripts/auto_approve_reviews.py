"""Decide the review tickets of collected pages without a reviewer, from a point to return to.

A directory collection of a site fills the review queue with the whole site. The information Agent
says for every page whether it is worth filing, and the platform now decides a collected page's
ticket as the page is filed (campus_material_review.settle_automatically) on one judgement that the
queue also shows: worth filing is approved, unrelated / expired / already filed is rejected, and
what needs a person is left with the reason. Tickets filed before that — or while it was switched
off — are decided here, through the same function and so through the same path as the review page.

Nobody reads approved pages, so ``apply`` first records a knowledge checkpoint when anything is to
be approved: every version the libraries hold at that moment. ``restore`` takes the libraries back
to one by undoing the automatic approvals it did not contain. What people approved, edited or
withdrew since is not touched. An automatic rejection is reopened by ``reopen``.

Usage (inside the app container)::

    python scripts/auto_approve_reviews.py plan                       # what apply would do; changes nothing
    python scripts/auto_approve_reviews.py apply --account teacher01  # checkpoint, then decide
    python scripts/auto_approve_reviews.py refile --apply             # read pages whose run was interrupted again
    python scripts/auto_approve_reviews.py reopen 207 --apply --operator actual-operator
    python scripts/auto_approve_reviews.py reclassify --apply         # operations pages the rule files as 工作资料
    python scripts/auto_approve_reviews.py school-wide --apply        # filed material is for the whole school
    python scripts/auto_approve_reviews.py notices                    # tickets that hold only a document viewer's notice
    python scripts/auto_approve_reviews.py retry                      # pages a collection gave up on
    python scripts/auto_approve_reviews.py checkpoints                # checkpoints, and what was approved since
    python scripts/auto_approve_reviews.py restore 3                  # what rolling back to checkpoint 3 does
    python scripts/auto_approve_reviews.py restore 3 --apply --operator actual-operator

``apply`` refuses while pages the category rule calls work information still wait under another
category: approving them would publish them where students search.
"""
import argparse
import logging
import sys
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import campus.checkpoints as campus_checkpoints  # noqa: E402
import campus.crawler as crawler  # noqa: E402
import campus.dify as campus_dify  # noqa: E402
from campus.files import FORMATS  # noqa: E402
import campus.indexing as campus_indexing  # noqa: E402
import campus.operations as operations  # noqa: E402
import campus.material_review as review  # noqa: E402
import campus.tasks as campus_tasks  # noqa: E402
from identity import connect  # noqa: E402

NAMES = {"approved": "自动通过", "rejected": "自动拒绝", review.REVIEW: "待人工审核"}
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
    for ticket_id, account in review.waiting(db, args.source):
        if not only or ticket_id in only:
            yield ticket_id, account


def show(db, ticket_id, outcome):
    category, audience, title = describe(db, ticket_id) or ("", "", "")
    if outcome is None:
        return f"{ticket_id:>4} 不在待审核中  {title[:40]}"
    action, reason = outcome
    return (f"{ticket_id:>4} {NAMES[action]:<5} {category} · {audience}  {title[:40]}"
            + (f"   ← {reason}" if reason else ""))


def only_ids(text):
    return {int(part) for part in text.split(",") if part.strip()}


def reclassify(db, args):
    changed = review.reclassify_pending(db, args.source, apply=args.apply)
    db.commit()
    for item in changed:
        print(f"{item['id']:>4} {item['before']:<6} → 工作资料  {item['title'][:48]}")
    print(f"{'已归入工作资料' if args.apply else '计划归入工作资料'}：{len(changed)} 张")
    if changed and not args.apply:
        print("未写入。加 --apply 执行。")


def school_wide(db, args):
    changed = review.school_wide(db, apply=args.apply)
    db.commit()
    for version_id, title, department, category in changed[:20]:
        print(f"{version_id:>6} {department} → 全校  {category}  {title[:44]}")
    if len(changed) > 20:
        print(f"       … 共 {len(changed)} 个版本")
    print(f"{'已改为全校可检索' if args.apply else '计划改为全校可检索'}：{len(changed)} 个版本"
          + ("，索引循环会重新打上范围标记" if args.apply and changed else ""))
    if changed and not args.apply:
        print("未写入。加 --apply 执行。")


def plan(db, args, config):
    counts = {}
    for ticket_id, account in chosen(db, args):
        outcome = ((review.REVIEW, "找不到提交人") if account is None
                   else review.settle_automatically(db, ticket_id, account, config, dry=True))
        print(show(db, ticket_id, outcome))
        key = outcome[0] if outcome else "不在待审核中"
        counts[key] = counts.get(key, 0) + 1
    db.rollback()
    print("计划：", {NAMES.get(key, key): count for key, count in counts.items()})


def apply(db, args, config):
    waiting = review.reclassify_pending(db, args.source)
    if waiting:
        raise SystemExit(f"有 {len(waiting)} 张采购、招标或人事类工单还归在其他类别，先执行 reclassify --apply。")
    tickets = list(chosen(db, args))
    if not tickets:
        print("没有待处理的采集工单。")
        return
    # The plan first, so that the checkpoint is taken only when something is about to be filed.
    verdicts = {ticket_id: (None if account is None else review.settle_automatically(db, ticket_id, account, config, dry=True))
                for ticket_id, account in tickets}
    db.commit()
    approving = [ticket_id for ticket_id, outcome in verdicts.items() if outcome and outcome[0] == "approved"]
    checkpoint = None
    if approving:
        account = db.execute("SELECT id FROM ssap_staff WHERE login=%s AND active", (args.account,)).fetchone()
        if not account:
            raise SystemExit(f"账号 {args.account} 不存在或已停用")
        checkpoint = campus_checkpoints.create(
            db, account[0], args.name or f"自动通过 {len(approving)} 张工单前", args.note)
        db.commit()
        held = campus_checkpoints.get(db, checkpoint)
        print(f"已记录知识库回滚点 #{checkpoint}「{held[1]}」：知识库现有 {len(held[4])} 个版本")
    done = {name: 0 for name in NAMES.values()}
    done["失败"] = 0
    for ticket_id, submitter in tickets:
        if submitter is None:
            # Nobody is recorded as having filed it, so nobody can stand as its reviewer.
            done[NAMES[review.REVIEW]] += 1
            print(f"{ticket_id:>4} {NAMES[review.REVIEW]:<5} 找不到提交人")
            continue
        try:
            outcome = review.settle_automatically(db, ticket_id, submitter, config)
            db.commit()
        except Exception as error:  # noqa: BLE001 - report and continue with the next ticket
            db.rollback()
            done["失败"] += 1
            print(f"工单 {ticket_id} 失败：{error}", file=sys.stderr)
            continue
        done[NAMES.get(outcome[0] if outcome else "", "不在待审核中")] += 1
        print(show(db, ticket_id, outcome))
    print("结果：", done)
    if checkpoint:
        print(f"回滚：python scripts/auto_approve_reviews.py restore {checkpoint} --apply --operator <执行人>")


def refile(db, args):
    only = only_ids(args.only_ids)
    tickets = [row[0] for row in db.execute("""
        SELECT t.id FROM material_review_tickets t
        WHERE t.status='pending' AND t.relevance='' AND EXISTS (SELECT 1 FROM web_pages p WHERE p.ticket=t.id)
        ORDER BY t.id
    """).fetchall() if not only or row[0] in only]
    if not tickets:
        print("没有整理中断、没有判定的采集工单。")
        return
    if not args.apply:
        for ticket_id in tickets:
            title = db.execute("SELECT material->>'title' FROM material_review_tickets WHERE id=%s", (ticket_id,)).fetchone()
            print(f"{ticket_id:>4} 重新整理  {title[0][:48] if title else ''}")
        print(f"将重新整理 {len(tickets)} 张。未写入。加 --apply 执行。")
        return
    for outcome in campus_tasks.refile(db, tickets):
        db.commit()
        if outcome["reason"]:
            print(f"{outcome['id']:>4} 未重新整理：{outcome['reason']}")
            continue
        if outcome["ticket"] is None:      # an attachment: queued on its task again, to be read like any other page
            print(f"{outcome['id']:>4} → {outcome['stage']}")
            continue
        status = db.execute("SELECT status, relevance, reviewer_note FROM material_review_tickets WHERE id=%s",
                            (outcome["ticket"],)).fetchone()
        print(f"{outcome['id']:>4} → 工单 {outcome['ticket']}  {status[0]}（{status[1] or '无判定'}）"
              + (f"  {status[2]}" if status[2] else ""))


def reopen(db, args):
    only = only_ids(args.only_ids)
    tickets = [row[0] for row in db.execute("""
        SELECT id FROM material_review_tickets WHERE status='rejected' AND version_id IS NULL
          AND reviewer_note LIKE %s ORDER BY id
    """, (review.AUTO_REJECT + "%",)).fetchall() if not only or row[0] in only]
    for ticket_id in tickets:
        note = db.execute("SELECT reviewer_note FROM material_review_tickets WHERE id=%s", (ticket_id,)).fetchone()[0]
        print(f"{ticket_id:>4} 自动拒绝 → 待审核  {note}")
    if not args.apply:
        print(f"将恢复 {len(tickets)} 张。未写入。加 --apply --operator <执行人> 执行。")
        return
    review.reopen_rejected(db, tickets, args.operator)
    db.commit()
    print(f"已恢复 {len(tickets)} 张自动拒绝的工单。")


# What a page says when it only presents a document through a viewer. Such a notice was filed as if
# it were the document (2026-12-17); the crawler now files the document itself.
NOTICE = r"(无法在线浏览|下载此 PDF 文件|安装后即可在线浏览)"
# Why a collection gave up on a page, and whether reading it again can mend it. A dead link (404) and
# a site that answers a download with a page are left alone.
AGAIN = ("正文或整理结果不符合要求", "资料整理服务不可用", "连接网站或解析网页失败", "资料重复或版本冲突",
         "文件实际是旧版 Excel 文件，请另存为新版格式后上传",   # read since 2026-12-19
         "学校公告附件下载失败", "学校公告读取失败，请检查下载权限及学校服务")   # OA attachment token / read
AS_FILE = ("网页超出读取限制", "仅支持 HTML 网页")
DOWNLOAD = "/system/_content/download.jsp"


def wake(db, job):
    """A finished collection reads its pages again; a running one never stopped doing so."""
    db.execute("""UPDATE web_collections SET state='queued',next_run=now(),message=''
                 WHERE id=%s AND state IN ('done','partial','failed')""", (job,))


def notice_text(body):
    """What the crawler read as a page's article text: the three header lines come first."""
    lines = (body or "").split("\n", 3)
    return lines[3] if len(lines) == 4 and lines[1].startswith("原文链接：") else "x"


def notices(db, args, config):
    """Pages whose ticket holds only a viewer's notice for a document. The ticket goes, with the
    version it put into the library, and the page is read again: the crawler now files the page as
    the document it presents (campus_tasks.file_document), under the page's own address."""
    only = only_ids(args.only_ids)
    found = db.execute("""
        SELECT t.id,t.status,t.auto_approved,t.version_id,t.document,p.id,p.job,p.url,t.material->>'title',t.material->>'body'
        FROM material_review_tickets t JOIN web_pages p ON p.ticket=t.id
        WHERE t.material->>'body' ~ %s ORDER BY t.id""", (NOTICE,)).fetchall()
    rows = [row for row in found if not only or row[0] in only]
    # The same words occur in a real article that links a PDF: only a page that says nothing but a
    # viewer's or a download's instruction qualifies (campus_crawler.presents_only_attachments).
    rows = [row for row in rows if crawler.presents_only_attachments(notice_text(row[9]))]
    for ticket_id, status, auto, version_id, _, page_id, job_id, url, title, _ in rows:
        waiting, filed = db.execute("""SELECT count(*) FILTER (WHERE ticket IS NULL),count(*)
            FROM web_pages WHERE parent_url=%s AND attachment_name<>''""", (url,)).fetchone()
        print(f"{ticket_id:>4} {status:<8} {'自动' if auto else '人工'} 版本 {version_id or '-':>5}  网页 {page_id}"
              f"（任务 {job_id}）  附件行 {waiting} 待读 / {filed - waiting} 已提单  {title[:34]}")
    if not args.apply:
        filed = sum(1 for row in rows if db.execute("""SELECT 1 FROM web_pages WHERE parent_url=%s AND attachment_name<>''
                         AND (ticket IS NOT NULL OR checked IS NOT NULL) LIMIT 1""", (row[7],)).fetchone())
        print(f"将移除 {len(rows)} 张工单及其版本；{len(rows) - filed} 页重新采集，{filed} 页的正文已由附件行入库、不再重采。"
              "未写入。加 --apply --operator <执行人> 执行。")
        return
    removed = kept = 0
    for ticket_id, status, auto, version_id, document, page_id, job_id, url, title, _ in rows:
        with db.transaction():
            # The index loop's own lock: it must not be half way through the version being removed.
            db.execute("SELECT pg_advisory_xact_lock(%s)", (campus_checkpoints.INDEX_LOCK,))
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 318622))", (document,))
            if version_id is not None and db.execute("""SELECT 1 FROM campus_versions WHERE superseded_by=%s UNION ALL
                    SELECT 1 FROM campus_wall_observations WHERE catalog_id=%s UNION ALL
                    SELECT 1 FROM ssap_catalog_links WHERE catalog_id=%s LIMIT 1""", (version_id,) * 3).fetchone():
                print(f"工单 {ticket_id} 未移除：版本被其他版本或数据引用")
                continue
            db.execute("UPDATE web_pages SET ticket=NULL WHERE ticket=%s", (ticket_id,))
            db.execute("DELETE FROM web_revisions WHERE ticket=%s", (ticket_id,))
            db.execute("UPDATE chat_archive_receipts SET ticket_id=NULL WHERE ticket_id=%s", (ticket_id,))
            # The ticket refers to its version and the revision rows to the ticket: in that order.
            db.execute("DELETE FROM material_review_tickets WHERE id=%s", (ticket_id,))
            if version_id is not None:
                if config:
                    campus_indexing.retire(db, config, version_id)
                db.execute("DELETE FROM campus_dify_index WHERE version_id=%s", (version_id,))
                db.execute("DELETE FROM campus_versions WHERE id=%s", (version_id,))
            # The document was also queued as a file of its own. Filed already, it stays as it is and
            # the page is not read again (a second copy would only be refused as its duplicate); still
            # queued, it will be filed the same way. Only a page without such a row is read again,
            # which now files the page as the document it presents.
            filed = db.execute("""SELECT count(*) FROM web_pages WHERE parent_url=%s AND attachment_name<>''
                                  AND (ticket IS NOT NULL OR checked IS NOT NULL)""", (url,)).fetchone()[0]
            if filed:
                db.execute("UPDATE web_pages SET stage='正文为附件，由附件行入库',checked=now(),ticket=NULL WHERE id=%s",
                           (page_id,))
                kept += 1
            else:
                db.execute("""DELETE FROM web_pages WHERE parent_url=%s AND attachment_name<>''
                              AND ticket IS NULL AND checked IS NULL""", (url,))
                db.execute("UPDATE web_pages SET stage='queued',checked=NULL,ticket=NULL WHERE id=%s", (page_id,))
                wake(db, job_id)
            operations.audit(db, "material-review-remove", str(ticket_id), args.operator)
        removed += 1
        print(f"已移除工单 {ticket_id}，网页 {page_id} " + ("的附件已入库" if filed else "重新采集"))
    print(f"已移除 {removed} 张工单，其中 {kept} 张的正文已由附件行入库。")


def retry(db, args):
    """Pages a collection gave up on are read again: refused for a phone number, a scanned or long
    PDF, a download address without a file name, a run that did not finish. Dead links and sites that
    answer a download with a page are listed and left."""
    rows = db.execute("""
        SELECT p.id,p.job,j.root,j.state,p.stage,p.url,p.attachment_name,p.title FROM web_pages p
        JOIN web_collections j ON j.id=p.job WHERE p.stage LIKE '失败 · %' ORDER BY p.job,p.id""").fetchall()
    if getattr(args, "jobs", ""):      # only the tasks named; the others' pages are left as they are
        wanted = only_ids(args.jobs)
        rows = [row for row in rows if row[1] in wanted]
    again, convert, kept, jobs = [], [], [], {}
    for page_id, job_id, root, state, stage, url, name, title in rows:
        reason = stage.split(" · ", 1)[1]
        address = urlsplit(url).path
        file_address = DOWNLOAD in address or PurePosixPath(unquote(address)).suffix.lower() in FORMATS
        if reason in AGAIN or reason.split("：", 1)[0] in AGAIN or reason in AS_FILE and file_address:
            jobs.setdefault(job_id, [root, state])
            (convert if file_address and not name else again).append((page_id, job_id, url, root, name or title))
        else:
            kept.append((page_id, job_id, reason, name or title))
    print(f"重新读取 {len(again)} 页；按附件重新读取 {len(convert)} 页；不处理 {len(kept)} 页。")
    for page_id, job_id, url, root, name in convert:
        print(f"  转为附件 {page_id:>5}（任务 {job_id}）{name[:30]}  {url[:90]}")
    left = {}
    for page_id, job_id, reason, name in kept:
        left.setdefault(reason, []).append((page_id, job_id, name))
    for reason, items in left.items():
        print(f"  不处理 {len(items)} 页：{reason}，如 网页 {items[0][0]}（任务 {items[0][1]}）{items[0][2][:30]}")
    print("  任务：" + "，".join(f"{job}（{state}）{sum(1 for p in again + convert if p[1] == job)} 页" for job, (_, state) in jobs.items()))
    if not args.apply:
        print("未写入。加 --apply --operator <执行人> 执行。")
        return
    for page_id, *_ in again:
        db.execute("UPDATE web_pages SET stage='queued',checked=NULL WHERE id=%s", (page_id,))
    for page_id, job_id, url, root, name in convert:
        # The site's download address carries no file name: a placeholder until the bytes say what it is.
        label = name if PurePosixPath(unquote(urlsplit(url).path)).suffix.lower() in FORMATS else "附件.bin"
        db.execute("""UPDATE web_pages SET attachment_name=%s,title=%s,stage='queued',checked=NULL,
                      parent_url=coalesce(nullif(parent_url,''),%s) WHERE id=%s""", (label, label, root, page_id))
    for job in jobs:
        wake(db, job)
    db.commit()
    print(f"已重新排队 {len(again) + len(convert)} 页。")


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
        since = campus_checkpoints.automatic_since(db, row)
        live = sum(1 for ticket in since if ticket[3] in ("published", "pending"))
        print(f"#{row[0]} {stamp(row[3])} 「{row[1]}」 {row[2][:50]}")
        print(f"     记录时 {len(row[4])} 个版本；此后自动通过 {len(since)} 张，其中 {live} 张仍在知识库")
        difference = campus_checkpoints.compare(db, row)
        for (source, category, automatic), count in sorted(difference["added"].items()):
            print(f"     {'自动' if automatic else '人工'}新增 {count:>4}  {category} · {source}")
        for (source, category), count in sorted(difference["removed"].items()):
            print(f"     已不在库 {count:>4}  {category} · {source}")
        if config:
            libraries(config, row)


def restore(db, args, config):
    checkpoint = campus_checkpoints.get(db, args.checkpoint)
    only = only_ids(args.only_ids)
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
    for name in ("reclassify", "school-wide", "refile", "reopen", "notices", "retry", "plan", "apply"):
        command = commands.add_parser(name)
        if name in ("reclassify", "plan", "apply"):
            command.add_argument("--source", help="only tickets of this registered source")
        if name != "school-wide":
            command.add_argument("--only-ids", default="", help="comma-separated ticket ids; others are left alone")
        if name not in ("plan", "apply"):
            command.add_argument("--apply", action="store_true", help="write; default only prints the plan")
        if name in ("reopen", "notices", "retry"):
            command.add_argument("--operator", default="", help="执行人的校内审计标识")
        if name == "retry":
            command.add_argument("--jobs", default="", help="comma-separated task ids; the pages of other tasks are left alone")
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
    if args.command in ("restore", "reopen", "notices", "retry") and args.apply and not args.operator:
        raise SystemExit("写入需要 --operator（审计标识）。")
    if args.command == "restore" and args.apply and not config:
        raise SystemExit("回滚需要 Dify 知识库配置（移除文档）。")
    with connect() as db:
        {"reclassify": lambda: reclassify(db, args), "school-wide": lambda: school_wide(db, args),
         "plan": lambda: plan(db, args, config), "apply": lambda: apply(db, args, config),
         "refile": lambda: refile(db, args), "reopen": lambda: reopen(db, args),
         "notices": lambda: notices(db, args, config), "retry": lambda: retry(db, args),
         "checkpoints": lambda: checkpoints(db, config), "restore": lambda: restore(db, args, config)}[args.command]()


if __name__ == "__main__":
    main()
