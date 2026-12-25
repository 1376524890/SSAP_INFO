#!/usr/bin/env python3
"""Re-read the dates of already-filed materials through the Dify validity-review workflow.

Existing materials were filed before the information Agent's date fields reached the platform, so
event notices whose date sits in prose (「会期：2026年9月22日」) never got an ``expires_on`` and stay
current forever. New material is dated at ingest; this script is for the backlog. Every proposed
date is checked against the material's own text before it is written.

    python scripts/review_validity.py status
    python scripts/review_validity.py run --batch 20            # one batch, dry run (prints the plan)
    python scripts/review_validity.py run --batch 20 --apply
    python scripts/review_validity.py drain --apply --operator 实际操作人   # until nothing is left
    python scripts/review_validity.py reopen                               # materials read as「no date」that the
    python scripts/review_validity.py reopen --apply                       # year-less / term rules can now date
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import campus.intake as campus_intake
import campus.validity_review as review
from campus.store import today
from identity import connect


def pending(db):
    """The same set candidates() would send to the model; versions with no dated line are not counted."""
    rows = db.execute("""SELECT v.body FROM campus_versions v JOIN campus_documents d ON d.key=v.document
        JOIN campus_sources s ON s.key=d.source
        WHERE v.state IN ('published','archived') AND NOT v.deadline_reviewed AND s.active
          AND v.wall_observation_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM ssap_catalog_links t WHERE t.catalog_id=v.id)
          AND NOT EXISTS (SELECT 1 FROM campus_wall_observations w WHERE w.catalog_id=v.id)""").fetchall()
    return sum(1 for (body,) in rows if review.evidence(body))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("status", "run", "drain", "reopen"))
    parser.add_argument("--batch", type=int, default=review.BATCH)
    parser.add_argument("--apply", action="store_true", help="write the dates; without it only print the plan")
    parser.add_argument("--operator", default="", help="recorded in the audit log")
    args = parser.parse_args()
    if not review.configured():
        sys.exit("缺少 DIFY_VALIDITY_REVIEW_KEY 或 DIFY_CHAT_BASE_URL，请在 app 容器里运行")
    with connect() as db:
        db.autocommit = True
        if args.command == "status":
            print(f"待复核 {pending(db)} 份")
            return
        if args.command == "reopen":
            # Materials judged「no date」before the review could read a year-less date or a term: back to the queue,
            # where the background loop reads them again. Prints the ids without --apply.
            ids = review.reopen(db, args.apply)
            print(f"{'已退回待复核' if args.apply else '可退回待复核'} {len(ids)} 份")
            return
        total = 0
        while True:
            rows = review.candidates(db)[:args.batch]
            if not rows:
                break
            proposal, run_id = review.run_batch(rows, today())
            verdicts = review.accepted(rows, proposal, today())
            if not args.apply:
                print(f"运行 {run_id}：{len(rows)} 份，{len(verdicts)} 份可写入")
                for vid, title, *_ in rows:
                    match = next((v for v in verdicts if v[0] == vid), None)
                    print(f"  {vid:>6}  {title[:40]:<40}  {match[1] if match else '—'}")
                return
            with db.transaction():
                review.apply(db, verdicts, today(), rows)
            # A batch that produced nothing must still be marked reviewed, or the loop never ends.
            with db.transaction():
                db.execute("""UPDATE campus_versions SET deadline_reviewed=true, validity_reviewed_on=%s,
                    validity_confidence='none' WHERE id=ANY(%s) AND NOT deadline_reviewed""",
                           (today(), [vid for vid, *_ in rows if vid not in {v[0] for v in verdicts}]))
            total += len(verdicts)
            print(f"运行 {run_id}：{len(rows)} 份，{len(verdicts)} 份写入（累计 {total}）", flush=True)
            if args.command == "run" or not rows:
                break
        print(f"完成：{total} 份写入日期，剩余待复核 {pending(db)} 份")


if __name__ == "__main__":
    main()
