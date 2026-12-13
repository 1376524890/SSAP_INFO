"""Read-only checks run inside the configured application container."""
import json
import os

from psycopg.rows import dict_row

import campus_dify
import campus_store
import campus_wall_pipeline as wall
from campus_wall_semantics import classify_posts
from identity import connect


def retrieval_target(db, datasets):
    user = db.execute("SELECT id,role FROM accounts WHERE login='teacher01' AND active AND role='teacher'").fetchone()
    if not user:
        raise SystemExit("教师验收账号不可用")
    scope = campus_store.profile(db, {"account_id": user[0], "role": user[1]}, insights=True)
    with db.cursor(row_factory=dict_row) as cur:
        row = cur.execute("""
            SELECT visible.id,visible.title,i.marker,i.document_id,i.dataset_id
            FROM (SELECT v.id,v.title
        """ + campus_store.VISIBLE_VERSION_SQL + """
            ) visible JOIN campus_dify_index i ON i.version_id=visible.id
            WHERE i.ready AND i.dataset_id=ANY(%(datasets)s) AND i.document_id IS NOT NULL
            ORDER BY visible.id DESC LIMIT 1
        """, dict(scope, today=campus_store.today(),
                  datasets=list(datasets))).fetchone()
    return row


def check_retrieval(db, knowledge):
    row = retrieval_target(db, knowledge.datasets.values())
    if not row:
        return "缺少当前教师可见且已索引的资料，未验证检索"
    allowed = {str(row["document_id"]): (row["id"], str(row["marker"]))}
    records = knowledge.retrieve(row["title"], [row["marker"]], dataset=row["dataset_id"])
    if not list(campus_dify.matched_segments(records, allowed)):
        raise SystemExit("教师知识库检索未命中授权版本")
    return "已通过授权资料检索及版本核对"


def observations(db):
    summary = {}
    for board in wall.BOARDS:
        row = db.execute("""
            SELECT observed_at,status,raw_entries,result->>'run_id',failed,index_timed_out_at
            FROM campus_wall_observations WHERE scope=%s AND board=%s
            ORDER BY observed_at DESC,id DESC LIMIT 1
        """, (wall.SCHOOL, board)).fetchone()
        if not row:
            summary[board] = "尚无采集记录"
            continue
        observed, status, entries, run, failed, timed_out = row
        count = sum(1 for _ in classify_posts(entries or []))
        state = ("模拟结果" if run == "simulated-local" else "已有研判" if run else
                 "研判暂停" if failed else "索引超时" if timed_out else "暂无研判编号")
        summary[board] = f"{observed.astimezone(wall.CLOCK).isoformat()}，{status}，有效 {count} 条，{state}"
    return summary


if __name__ == "__main__":
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        result = observations(db)
        result["retrieval"] = check_retrieval(db, campus_dify.configuration())
        result["intake"] = "已配置接收凭据" if os.getenv("CAMPUS_WALL_TOKENS") else "未配置接收凭据"
        print(json.dumps(result, ensure_ascii=False))
