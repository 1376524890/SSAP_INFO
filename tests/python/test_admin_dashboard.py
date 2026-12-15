"""PostgreSQL regression tests for the admin dashboard metrics and change feed."""
import os
import unittest
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException

import campus_admin
import campus_operations as operations
import identity
from campus_store import today


def seed(db):
    """Use synthetic data only; no Dify/network calls."""
    prefix = "dashboard-" + uuid4().hex[:10]
    operations.register(db, operations.Source(
        key=prefix, name="演示资料来源", kind="部门新闻", owner="信息学院",
        homepage="https://example.edu/", department="信息学院", cadence="按需更新",
    ))
    version_id = None
    for number, (title, body) in enumerate((
        ("新生报到办理说明", "请在迎新大厅领取入学材料，关键词：签到凭证。"),
        ("实习就业办事指南", "请到演示服务点办理实习证明。"),
        ("图书馆开放时间调整", "自下周起延长周末开放时间。"),
    ), 1):
        document = f"{prefix}-{number}"
        operations.stage(db, operations.Material(
            document=document, source=prefix, version="第1版", title=title,
            category="新闻", keywords=["信息学院"], publisher="信息学院",
            audience="全校学生", audience_roles=["student","teacher"], department="信息学院",
            original_url="https://example.edu/news/" + str(number), body=body,
            effective_on=today()-timedelta(days=4),
        ))
        version = db.execute("SELECT id FROM campus_versions WHERE document=%s", (document,)).fetchone()[0]
        operations.activate_version(db, document, version)
        operations.audit(db, "publish", document + ":第1版", "demo")
        if number == 1:
            version_id = version
            operations.audit(db, "material-access", f"{version_id} {{}}", "demo")
            operations.audit(db, "tool_result_used", '{"context":"demo"}', "dify-audit")
    return prefix, version_id


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要隔离 PostgreSQL")
class AdminDashboard(unittest.TestCase):
    def test_aggregates_deduplicate_and_use_only_completed_retrievals(self):
        with identity.connect() as db, db.transaction(force_rollback=True):
            ctx = db, {}
            before = campus_admin.dashboard(ctx)
            prefix, version_id = seed(db)
            for _ in range(2):
                operations.audit(db, "dify_turn", '{"role":"student"}', prefix)
            for n, status in enumerate(("succeeded", "succeeded", "failed")):
                db.execute("""
                    INSERT INTO dify_tool_invocations(invocation_id,request_context_hash,account_id,app,status,completed_at,result_version_ids)
                    VALUES(%s,%s,1,'student',%s,now(),%s)
                """, (f"{prefix}-{n}", prefix if n < 2 else prefix+"-failed", status, [version_id]))
            after = campus_admin.dashboard(ctx)
            self.assertEqual(len(after["activity"]), 7)
            self.assertEqual(after["activity"][-1]["student"], before["activity"][-1]["student"] + 1)
            self.assertEqual(after["activity"][-1]["teacher"], before["activity"][-1]["teacher"])
            before_n = next((g["n"] for g in before["recalls"] if g["label"] == "新闻"), 0)
            self.assertEqual(next(g["n"] for g in after["recalls"] if g["label"] == "新闻"), before_n + 1)

    def test_change_feed_filters_on_body_category_and_beijing_date(self):
        with identity.connect() as db, db.transaction(force_rollback=True):
            seed(db)
            args = dict(q="签到凭证", category="新闻", start=today(), end=today(), offset=0, ctx=(db, {}))
            response = campus_admin.material_changes(**args)
            self.assertIn("新闻", response["categories"])
            self.assertEqual({row["action"] for row in response["items"]}, {"publish","material-access"})
            self.assertTrue(all(row["title"] == "新生报到办理说明" for row in response["items"]))
            self.assertIsNotNone(response["items"][0]["happened_at"])
            self.assertFalse(campus_admin.material_changes(**{**args, "category": "政策"})["items"])
            self.assertFalse(campus_admin.material_changes(**{**args, "start": None, "end": today()-timedelta(days=1)})["items"])
            with self.assertRaises(HTTPException):
                campus_admin.material_changes(**{**args, "end": today()-timedelta(days=1)})
