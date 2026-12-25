"""PostgreSQL regression tests for the admin dashboard metrics and change feed."""
import os
import unittest
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException

import campus.admin as campus_admin
import campus.operations as operations
import identity
from campus.store import today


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
    def test_aggregates_count_distinct_published_versions_once_per_day_and_category(self):
        with identity.connect() as db, db.transaction(force_rollback=True):
            ctx = db, {}
            before = campus_admin.dashboard(ctx)
            prefix, _ = seed(db)
            # A repeated publish audit for the same version is not a second update.
            operations.audit(db, "publish", prefix + "-1:第1版", "demo")
            for _ in range(2):
                operations.audit(db, "dify_turn", '{"role":"student"}', prefix)
            after = campus_admin.dashboard(ctx)
            self.assertEqual([row["day"] for row in after["daily_updates"]],
                             [row["day"] for row in before["daily_updates"]])
            self.assertEqual(after["daily_updates"][-1]["n"], before["daily_updates"][-1]["n"] + 3)
            before_news = next((g["n"] for g in before["categories"] if g["label"] == "新闻"), 0)
            self.assertEqual(next(g["n"] for g in after["categories"] if g["label"] == "新闻"), before_news + 3)
            self.assertEqual(after["published"], before["published"] + 3)
            self.assertEqual(after["users"], before["users"])
            self.assertEqual(after["pending"], before["pending"])
            self.assertEqual(after["collected_today"], before["collected_today"])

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

    def test_today_collection_counts_only_new_indexed_documents(self):
        from hashlib import sha256
        import json

        with identity.connect() as db, db.transaction(force_rollback=True):
            ctx = db, {}
            baseline = campus_admin.dashboard(ctx)["collected_today"]
            source, _ = seed(db)

            def file(number, *, sequence=1, published=True, indexed=True, web=True, when="today"):
                key = "web-" + sha256(f"{source}:{number}".encode()).hexdigest()[:48] if web else f"{source}-upload-{number}"
                version = f"web-{sequence}-{sequence:012x}" if web else "v1"
                material = operations.Material(
                    document=key, source=source, version=version, title="合成测试资料",
                    category="新闻", keywords=["采集测试"], publisher="测试单位", audience="学生",
                    audience_roles=["student"], department="信息学院",
                    original_url=f"https://example.edu/{number}", body="用于验证采集统计的合成正文。",
                    effective_on=today()-timedelta(days=5),
                )
                operations.stage(db, material)
                v_id, = db.execute("SELECT id FROM campus_versions WHERE document=%s AND version=%s", (key, version)).fetchone()
                t_id, = db.execute("""
                    INSERT INTO material_review_tickets(source_id,document,version,material,payload_hash,run_id,
                        summary,quality_flags,version_note,is_synthetic,status,version_id)
                    VALUES(%s,%s,%s,%s::jsonb,'fixture','fixture','',ARRAY[]::text[],'',false,'approved',%s)
                    RETURNING id
                """, (source, key, version, json.dumps(material.model_dump(mode="json")), v_id)).fetchone()
                if indexed:
                    db.execute("""
                        INSERT INTO campus_dify_index(dataset_id,version_id,document_id,ready)
                        VALUES(gen_random_uuid(),%s,gen_random_uuid(),true)
                    """, (v_id,))
                if published:
                    operations.activate_version(db, key, v_id)
                    timestamp = """(((now() AT TIME ZONE 'Asia/Shanghai')::date + %s)::timestamp
                                    AT TIME ZONE 'Asia/Shanghai')"""
                    db.execute("INSERT INTO campus_audit(action,target,operator,recorded_at) "
                               "VALUES('publish',%s,'fixture'," + timestamp + ")",
                               (key + ":" + version, {"today": 0, "yesterday": -1, "tomorrow": 1}[when]))
                return key, version, t_id

            key, version, t_id = file(1)
            # Duplicate audits and multiple mirrored files/versions must not inflate a document count.
            operations.audit(db, "publish", key + ":" + version, "fixture")
            _, _, t_id = file(1, sequence=2)
            file(2, published=False)
            file(3, indexed=False)
            file(4, web=False)
            file(5, when="yesterday")
            file(5, sequence=2)
            file(6, when="tomorrow")
            # Today's publication time, not intake/approval time, controls the day.
            db.execute("UPDATE material_review_tickets SET submitted_at=now()-interval '2 days' WHERE id=%s", (t_id,))
            self.assertEqual(campus_admin.dashboard(ctx)["collected_today"], baseline + 1)
