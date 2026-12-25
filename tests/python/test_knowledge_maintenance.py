from datetime import datetime, time, timezone
import json
import os
from pathlib import Path
import unittest
from uuid import uuid4

import yaml
from campus.maintenance_plan import main


class WorkflowTests(unittest.TestCase):
    def test_deployed_code(self):
        path = Path(__file__).resolve().parents[2] / "dify/apps/knowledge-maintenance.app.yaml"
        graph = yaml.safe_load(path.read_text(encoding="utf-8"))["workflow"]["graph"]
        namespace = {}
        exec(next(n["data"]["code"] for n in graph["nodes"] if n["id"] == "plan"), namespace)
        for operation in ("archive", "cleanup", "both"):
            payload = json.dumps({"operation": operation, "items": []})
            self.assertEqual(namespace["main"](payload), main(payload))
            self.assertEqual(json.loads(main(payload)["proposal"]), {"review": [], "retire": []})


@unittest.skipUnless(os.environ.get("DATABASE_URL"), "requires PostgreSQL")
class DatabaseTests(unittest.TestCase):
    def test_schedule(self):
        from campus.maintenance import next_run
        now = datetime(2026, 12, 16, 19, tzinfo=timezone.utc)
        self.assertEqual(next_run("daily", 1, time(3), now).isoformat(), "2026-12-18T03:00:00+08:00")
        self.assertEqual(next_run("weekly", 4, time(3), now).isoformat(), "2026-12-24T03:00:00+08:00")
        self.assertIsNone(next_run("off", 1, time(3), now))

    def test_queue_and_archive(self):
        import identity
        import campus.maintenance as jobs
        import campus.tasks as campus_tasks
        with identity.connect() as db:
            try:
                job = jobs.enqueue(db, "both", "manual")[0]
                self.assertIsNone(jobs.enqueue(db, "cleanup", "manual"))
                account = db.execute("SELECT id FROM accounts WHERE role='admin' LIMIT 1").fetchone()[0]
                profile = dict(role="admin", department="", insights=False, account_id=account)
                tasks = campus_tasks.queue(db, profile)["items"]
                self.assertTrue(any(t.get("operation") == "both" and t["id"] == job for t in tasks))
                source = uuid4().hex
                document = uuid4().hex
                db.execute("""INSERT INTO campus_sources(key,name,kind,owner,homepage,department,cadence)
                  VALUES (%s,'中央财经大学','部门新闻','中央财经大学','https://www.cufe.edu.cn/','','每日')""", (source,))
                db.execute("INSERT INTO campus_documents(key,source) VALUES (%s,%s)", (document, source))
                vid = db.execute("""INSERT INTO campus_versions(document,version,title,category,keywords,publisher,
                  audience,department,audience_roles,position,original_url,body,effective_on,state)
                  VALUES (%s,'web-2475-633482f68646','商学院卓越学术讲坛2024年第11期','学工数据',ARRAY['讲坛'],
                  '中央财经大学','在校师生','',ARRAY['student','teacher'],'','https://www.cufe.edu.cn/info/1187/22378.htm',
                  '讲座时间：2024年6月27日（周四）10:00',DATE '2024-06-26','published') RETURNING id""",
                                 (document,)).fetchone()[0]
                rows = [r for r in jobs.candidates(db, "both") if r[0] == vid]
                request = {"operation": "both", "items": [dict(state=s,due=d,indexed=i) for _,s,d,i in rows]}
                plan = json.loads(main(json.dumps(request))["proposal"])
                self.assertEqual(jobs.apply_batch(db, "both", rows, plan), (1,0,0))
                self.assertEqual(db.execute("SELECT state FROM campus_versions WHERE id=%s", (vid,)).fetchone()[0],
                                 "archived")
                self.assertNotIn(vid, [r[0] for r in jobs.candidates(db, "both")])
            finally:
                db.rollback()
