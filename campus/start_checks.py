"""Read-only checks run inside the configured application container."""
import json
import os
import sys

from psycopg.rows import dict_row

import campus.dify as campus_dify
import campus.store as campus_store
import campus.wall_pipeline as wall
from campus.wall_semantics import classify_posts
from identity import connect


def retrieval_target(db, datasets):
    user = db.execute("SELECT id,role FROM ssap_demo WHERE login='teacher01' AND active AND role='teacher'").fetchone()
    if not user:
        raise SystemExit("教师验收账号不可用")
    access = db.execute("SELECT department,position,insights FROM ssap_staff_scope WHERE id=%s", (user[0],)).fetchone()
    if not access or not access[0] or not access[2]:
        raise SystemExit("教师验收账号缺少研判权限")
    scope = dict(account_id=user[0], role=user[1], department=access[0], position=access[1], insights=True)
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


def observations(db, dataset=None):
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
        if dataset:
            progress = db.execute("""
                WITH latest AS (
                    SELECT id,details_created_at FROM campus_wall_observations
                    WHERE scope=%s AND board=%s AND result IS NOT NULL
                    ORDER BY observed_at DESC,id DESC LIMIT 1
                )
                SELECT w.id,w.details_created_at,count(v.id),count(i.version_id) FILTER (WHERE i.ready)
                FROM latest w LEFT JOIN campus_versions v ON v.wall_observation_id=w.id AND v.state='published'
                LEFT JOIN campus_dify_index i ON i.version_id=v.id AND i.dataset_id=%s
                GROUP BY w.id,w.details_created_at
            """, (wall.SCHOOL, board, dataset)).fetchone()
            if progress:
                snapshot, created, total, ready = progress
                detail = f"明细索引就绪 {ready}/{total} 份" if created else "尚未生成明细"
                summary[board] += f"，已发布快照 {snapshot}，{detail}"
    return summary


def audit_mark(db, after=None):
    """Print the audit watermark, or judge the one student turn recorded after it.

    ``audit-mark`` with no argument prints ``max(campus_audit.id)``; with that value it reports
    whether exactly one ``dify_turn`` for student01 was written since and whether the platform
    audit recorded a completed retrieval tool call. Read-only either way.
    """
    if after is None:
        print(db.execute("SELECT COALESCE(max(id), 0) FROM campus_audit").fetchone()[0])
        return
    rows = db.execute("""
        SELECT a.target::jsonb FROM campus_audit a JOIN ssap_demo u ON a.operator=u.id::text
        WHERE a.id > %s AND a.action='dify_turn' AND u.login='student01' ORDER BY a.id
    """, (after,)).fetchall()
    if len(rows) != 1:
        print(f"student-turns-{len(rows)}")
        return
    agent = rows[0][0].get("agent") or {}
    completed = agent.get("completed_tools") or []
    print("retrieval-tool-completed" if any(name.endswith("ssap_student_material_retrieval") for name in completed)
          else "no-retrieval-tool")


if __name__ == "__main__":
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        if sys.argv[1:] == ["audit-mark"]:
            audit_mark(db)
        elif len(sys.argv) == 3 and sys.argv[1] == "audit-mark":
            audit_mark(db, int(sys.argv[2]))
        elif len(sys.argv) == 1:
            config = wall.configuration()
            result = observations(db, config[2] if config else None)
            result["retrieval"] = check_retrieval(db, campus_dify.configuration())
            result["intake"] = "已配置接收凭据" if os.getenv("CAMPUS_WALL_TOKENS") else "未配置接收凭据"
            print(json.dumps(result, ensure_ascii=False))
        else:
            raise SystemExit("用法：python -m campus.start_checks [audit-mark [水位线]]")
