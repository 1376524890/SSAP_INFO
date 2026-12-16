"""Business dates and the deployed Dify graphs for SSAP archival."""
from datetime import date, datetime, timedelta
from pathlib import Path
import unittest
import os
from uuid import uuid4

import yaml

from campus_freshness import archive_terms, lifecycle
from campus_store import reference_notice
from campus_version_governance import comparison
from campus_version_payload import document_deadline, event_window
from dify.apps import build_graphs


TITLE = "中央财经大学体育经济与管理学院行政岗位招聘启事（非事业编制）"
NOTICE = f"""{TITLE}
原文链接：https://www.cufe.edu.cn/info/1186/22276.htm
发文日期：2024-06-14

五、联系方式
有意应聘者请在2024年6月30日之前将个人简历及相关证明材料电子版发送到
中央财经大学人事处
中央财经大学体育经济与管理学院
2024年6月14日"""


class ArchiveLifecycle(unittest.TestCase):
    def test_recruitment_deadline(self):
        fields = comparison(
            {"document_text": NOTICE, "document": "web-ac52482cba7d96906b2c4c53375ba8208f0db3c8e9765504"},
            {"source": "ie.cufe.edu.cn", "lineage": []},
        )["metadata"]
        self.assertEqual(fields["effective_on"], "2024-06-14")
        self.assertEqual(fields["expires_on"], "2024-06-30")
        start, end = date(2024, 6, 14), date(2024, 6, 30)
        self.assertEqual(lifecycle(TITLE, "就业实习", start, end, end)[0], "published")
        self.assertEqual(lifecycle(TITLE, "就业实习", start, end, date(2024, 7, 1))[0], "archived")
        self.assertEqual(lifecycle(TITLE, "就业实习", start, end, date(2034, 6, 15))[0], "withdrawn")
        self.assertIn("已过期", reference_notice(dict(state="archived", title=TITLE, expires_on=end)))

    def test_age_is_strict(self):
        start = date(2024, 6, 14)
        for day, state in [(date(2029, 6, 14), "published"), (date(2029, 6, 15), "archived"),
                           (date(2034, 6, 14), "archived"), (date(2034, 6, 15), "withdrawn")]:
            self.assertEqual(lifecycle(TITLE, "就业实习", start, None, day)[0], state)
        self.assertIn("发布时间较早", reference_notice(dict(state="archived", title=TITLE, expires_on=None)))

    def test_durable_and_unknown(self):
        day = date(2034, 6, 15)
        for title in ("学校简介", "学院列表"):
            self.assertEqual(lifecycle(title, "新闻", date(2024, 6, 14), None, day)[0], "published")
        self.assertEqual(lifecycle(TITLE, "就业实习", date.min, None, day)[0], "published")
        self.assertEqual(lifecycle(TITLE, "就业实习", None, None, day)[0], "published")
        self.assertEqual(lifecycle(TITLE, "就业实习", date(2024, 6, 14), day, day)[0], "published")
        self.assertFalse(document_deadline("发文日期：2024-06-14"))

    def test_workflows(self):
        for name, build in (("student-retrieval", build_graphs.student_retrieval_graph),
                            ("staff-retrieval", build_graphs.staff_retrieval_graph)):
            file = Path(build_graphs.__file__).with_name(name + ".app.yaml")
            graph = yaml.safe_load(file.read_text(encoding="utf-8"))["workflow"]["graph"]
            self.assertEqual(graph, build())
            nodes = {n["id"]: n["data"] for n in graph["nodes"]}
            self.assertEqual(nodes["old_authorize_body"]["variables"][0]["value_selector"], ["start", "query"])
            self.assertFalse(any("dataset:archive" in n.get("dataset_ids", []) for n in nodes.values()))
            self.assertEqual([(e["source"], e["sourceHandle"]) for e in graph["edges"]
                              if e["target"] == "old_authorize_body"], [("fallback", "archive")])
            self.assertIn("reference_notice", nodes["old_normalise"]["code"])
            for node in nodes.values():
                if node["type"] == "code":
                    compile(node["code"], name, "exec")

    def test_lecture_in_generic_category(self):
        title = "商学院卓越学术讲坛2024年第11期：Managing Customer Returns in the Supply Chain"
        body = (title + "\n发文日期：2024-06-26\n讲座题目：Managing Customer Returns in the Supply Chain"
                "\n主讲人：陈静教授\n讲座时间：2024年6月27日（周四）10:00\n讲座地点：主教615会议室")
        fields = comparison(
            {"document_text": body, "document": "web-cb282604933f9de0cd30f913eaced87268a83ce374cf9a23"},
            {"source": "ie.cufe.edu.cn", "lineage": []})["metadata"]
        self.assertEqual(fields["expires_on"], "2024-06-27")
        self.assertEqual(fields["location"], "主教615会议室")
        terms = set(archive_terms(title))
        self.assertTrue(set(archive_terms("商学院卓越学术讲坛")).issubset(terms))
        self.assertTrue(set(archive_terms("customer returns")).issubset(terms))
        first, last = event_window(body)
        self.assertEqual(first, last)
        cutoff = datetime.fromisoformat(last)
        self.assertEqual(cutoff.isoformat(), "2024-06-27T10:00:00+08:00")
        for minute, state in [(-1, "published"), (0, "archived"), (1, "archived")]:
            now = cutoff + timedelta(minutes=minute)
            result = lifecycle(title, "学工数据", date(2024, 6, 26), cutoff.date(),
                               now.date(), cutoff=cutoff, now=now)
            self.assertEqual(result[0], state)
        notice = reference_notice(dict(state="archived", title=title, event_cutoff=cutoff))
        self.assertIn("2024-06-27 10:00", notice)
        self.assertIn("仅供参考", notice)


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class ArchiveDatabase(unittest.TestCase):
    def test_backfill_visibility_and_retention(self):
        import identity
        import campus_freshness
        import campus_store

        with identity.connect() as db:
            try:
                source = uuid4().hex
                document = uuid4().hex
                db.execute("""INSERT INTO campus_sources(key,name,kind,owner,homepage,department,cadence)
                    VALUES (%s,'中央财经大学','部门新闻','中央财经大学','https://www.cufe.edu.cn/','','每日')""",
                           (source,))
                db.execute("INSERT INTO campus_documents(key,source) VALUES (%s,%s)", (document, source))
                vid = db.execute("""INSERT INTO campus_versions(document,version,title,category,keywords,publisher,
                    audience,department,audience_roles,position,original_url,body,effective_on,state)
                    VALUES (%s,'web-2202-359a2fc8c233',%s,'就业实习',ARRAY['招聘','行政岗位'],'中央财经大学',
                    '在校师生','',ARRAY['student','teacher'],'','https://www.cufe.edu.cn/info/1186/22276.htm',
                    %s,DATE '2024-06-14','published') RETURNING id""", (document, TITLE, NOTICE)).fetchone()[0]
                scope = dict(role="student", department="", position="", insights=False)
                campus_freshness.refresh(db, date(2026, 12, 16))
                campus_freshness.refresh(db, date(2026, 12, 16))
                self.assertEqual(campus_store.authorized_candidates(db, scope, [vid]), [])
                found = campus_store.archive_candidates(db, scope, "体育经济与管理学院行政岗位招聘")
                self.assertIn(vid, found)
                row = campus_store.authorized_candidates(db, scope, [vid], archive=True)[0]
                self.assertEqual(row["expires_on"], date(2024, 6, 30))
                db.execute("UPDATE campus_versions SET audience_roles=ARRAY['teacher'] WHERE id=%s", (vid,))
                self.assertNotIn(vid, campus_store.archive_candidates(db, scope, "行政岗位招聘"))
                self.assertEqual(campus_store.authorized_candidates(db, scope, [vid], archive=True), [])
                campus_freshness.refresh(db, date(2034, 6, 15))
                self.assertEqual(db.execute("SELECT state,archive_terms FROM campus_versions WHERE id=%s",
                                            (vid,)).fetchone(), ("withdrawn", None))
            finally:
                db.rollback()
