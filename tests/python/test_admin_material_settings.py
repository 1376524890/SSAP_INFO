"""Admin material maintenance and model UX integration, without paid requests."""
import os
import unittest
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import HTTPException
import campus.admin as admin
import campus.analysis as campus_analysis
import identity
from campus.store import today
from test_admin_dashboard import seed


class AdminUploadPreview(unittest.TestCase):
    def test_preview_masks_identifiers_and_bounds_rows(self):
        _, rows = campus_analysis.parse("活动.csv", "活动编号,活动类别\nexample-id,志愿服务\n".encode(),
                                        "activities", {"activity_id":"活动编号","category":"活动类别"}, "")
        self.assertEqual(campus_analysis.preview_rows("activities", rows),
                         [{"activity_id":"已校验","category":"志愿服务"}])
        entries = {str(i): {"student_id": "digest", "award_name":"演示"} for i in range(8)}
        rows = campus_analysis.preview_rows("scholarships", entries)
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row["student_id"] == "已校验（脱敏）" for row in rows))


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要隔离 PostgreSQL")
class AdminMaterialSettings(unittest.TestCase):
    def test_metadata_edit_preserves_body_and_refreshes_only_the_selected_index(self):
        with identity.connect() as db, db.transaction(force_rollback=True):
            prefix, version = seed(db)
            ctx = db, {"login":"demo-admin"}
            detail = admin.material_detail(version, ctx)
            self.assertTrue(detail["editable"])
            before = detail["body"]
            db.execute("INSERT INTO campus_dify_index(dataset_id,version_id,document_id,ready,validity_tagged) VALUES(%s,%s,%s,true,true)", (uuid4(),version,uuid4()))
            expiry = today() + timedelta(days=30)
            settings = admin.MaterialSettings(department="信息学院", position="", roles=["teacher"], effective_on=today(),
                                              expires_on=expiry, admin_tags=["迎新","导览","迎新"])
            self.assertEqual(admin.edit_material_settings(version, settings, ctx), {"saved":True})
            detail = admin.material_detail(version, ctx)
            self.assertEqual(detail["body"], before)
            self.assertEqual(detail["expires_on"], expiry)
            self.assertEqual(detail["admin_tags"], ["迎新","导览"])
            self.assertEqual(detail["audience_roles"], ["teacher"])
            self.assertEqual(db.execute("SELECT ready,validity_tagged FROM campus_dify_index WHERE version_id=%s",(version,)).fetchone(), (False,False))
            rows = admin.inventory(prefix,0,"新闻","迎新","published","department","current","title","asc",ctx)
            self.assertEqual([row["id"] for row in rows], [version])
            event = admin.material_changes("迎新","新闻",None,None,0,ctx)
            self.assertIn("material-settings", {r["action"] for r in event["items"]})
            with self.assertRaises(HTTPException):
                admin.edit_material_settings(version, settings.model_copy(update={"expires_on":today()-timedelta(days=1)}), ctx)

    def test_model_discovery_and_unsaved_test_only_use_preset_and_record_usage(self):
        with identity.connect() as db, db.transaction(force_rollback=True):
            ctx = db, {"login":"demo-admin"}
            model = "demo-" + uuid4().hex
            item = admin.Model(provider="DeepSeek",model=model,secret="synthetic",input_rate=0,output_rate=0)
            url = "https://api.deepseek.com/models"
            with patch.object(admin.httpx,"get",return_value=httpx.Response(200,request=httpx.Request("GET",url),
                    json={"data":[{"id":model}]})) as get:
                r = admin.inspect_provider("DeepSeek",item,"models",ctx)
                self.assertEqual(r["models"], [model])
                self.assertEqual(get.call_args.args[0],url)
            url = "https://api.deepseek.com/chat/completions"
            with patch.object(admin.httpx,"post",return_value=httpx.Response(200,request=httpx.Request("POST",url),
                    json={"choices":[{"message":{"content":"OK"}}],"usage":{"prompt_tokens":3,"completion_tokens":1}})):
                r = admin.inspect_provider("DeepSeek",item,"test",ctx)
                self.assertTrue(r["ok"])
            report = admin.usage_report(7,model,ctx)
            self.assertEqual(len(report["daily"]),7)
            self.assertEqual(report["daily"][-1]["tokens"],4)
            self.assertEqual(report["providers"][0]["model"],model)
            self.assertFalse(db.execute("SELECT 1 FROM admin_ai WHERE model=%s",(model,)).fetchone())

    def test_usage_is_recorded_under_the_account_that_asked(self):
        """A chat turn is the signed-in user's; an administrator's model test has no user."""
        with identity.connect() as db, db.transaction(force_rollback=True):
            ctx = db, {"login": "demo-admin"}
            model = "demo-" + uuid4().hex
            student = {"account_id": 7, "login": "demo-student", "role": "student"}
            for prompt, completion in ((300, 50), (100, 20)):
                admin.record_usage(db, "Dify", model, {"prompt_tokens": prompt, "completion_tokens": completion},
                                   account=student, kind="chat", app="student_chat")
            admin.record_usage(db, "Dify", model, {"prompt_tokens": 5, "completion_tokens": 1}, kind="test")
            row = db.execute("SELECT account_id,login,role,kind,app FROM ai_usage WHERE model=%s ORDER BY id LIMIT 1",
                             (model,)).fetchone()
            self.assertEqual(row, (7, "demo-student", "student", "chat", "student_chat"))
            report = admin.usage_report(7, model, ctx)
            self.assertEqual([(u["login"], u["app"], u["calls"], u["prompt"], u["completion"]) for u in report["users"]],
                             [("demo-student", "student_chat", 2, 400, 70)])
            self.assertEqual(report["providers"][0]["calls"], 3)
