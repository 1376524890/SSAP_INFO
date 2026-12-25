"""Business dates and the deployed Dify graphs for SSAP archival."""
from datetime import date, datetime, timedelta
from pathlib import Path
import json
import unittest
import os
from uuid import uuid4

import yaml

import campus.dify as campus_dify
from campus.dify import Knowledge
from campus.freshness import archive_terms, lifecycle
from campus.store import reference_notice
from campus.version_governance import comparison
from campus.version_payload import document_deadline, event_window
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
            # The fallback retrieves the archive library, then the platform adds its directory matches.
            self.assertEqual(nodes["old_kr"]["dataset_ids"], ["dataset:archive"])
            archive_lanes = {k for k, n in nodes.items() if "dataset:archive" in n.get("dataset_ids", [])}
            self.assertEqual(archive_lanes, {"old_kr", "old_kr_public"} if "old_kr_public" in nodes else {"old_kr"})
            self.assertEqual([(e["source"], e["sourceHandle"]) for e in graph["edges"]
                              if e["target"] == "old_kr"], [("fallback", "archive")])
            self.assertEqual(nodes["old_authorize_body"]["variables"][0]["value_selector"], ["old_candidates", "candidates"])
            self.assertEqual(nodes["old_authorize_body"]["variables"][1]["value_selector"], ["start", "query"])
            self.assertEqual([e["source"] for e in graph["edges"] if e["target"] == "old_authorize_body"], ["old_candidates"])
            archive_filters = nodes["old_kr"]["metadata_filtering_conditions"]["conditions"]
            self.assertIn({"name": "publish_status", "comparison_operator": "is", "value": "archived"}, archive_filters)
            self.assertFalse(any(c["name"].startswith("ssap_") for c in archive_filters), "archived material is found whatever its dates")
            if "old_kr_public" in nodes:
                self.assertEqual(nodes["old_kr_public"]["dataset_ids"], ["dataset:archive"])
                self.assertIn({"name": "department", "comparison_operator": "is", "value": "public"},
                              nodes["old_kr_public"]["metadata_filtering_conditions"]["conditions"])
                self.assertEqual([e["source"] for e in graph["edges"] if e["target"] == "old_candidates"], ["old_merge"])
            else:
                self.assertEqual([e["source"] for e in graph["edges"] if e["target"] == "old_candidates"], ["old_kr"])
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

    def test_seminar_date_in_prose(self):
        """「会期：2026年9月22日」 carries the event date without a clock time; the notice is current
        through that day and archived by the next refresh."""
        from datetime import datetime
        title = "第九届龙马会计与财务学术研讨会将于2026年9月22日举行"
        body = title + "\n原文链接：https://www.cufe.edu.cn/info/1187/27746.htm\n发文日期：2026-09-10\n\n会期：2026年9月22日（周二）\n时间 | 9月22日议程\n8:30-9:00 | 签到"
        first, last = event_window(body)
        self.assertEqual((first, last), ("2026-09-22", "2026-09-22"))
        fields = comparison({"document_text": body, "document": "web-74f0097d8e03a943f602038c1bd57e10b299f486d2cf555c"},
                            {"source": "ie.cufe.edu.cn", "lineage": []})["metadata"]
        self.assertEqual(fields["effective_on"], "2026-09-10")
        self.assertEqual(fields["expires_on"], "2026-09-22")
        exam = "关于2026年12月全国大学英语六级考试安排的通知\n考试时间：2026年12月12日 15:00-17:25"
        self.assertEqual(event_window(exam)[1], "2026-12-12T17:25:00+08:00")

    def test_validity_review_accepts_only_dates_in_the_text(self):
        import campus.validity_review as review
        day = date(2026, 12, 17)
        body = ("第九届龙马会计与财务学术研讨会\n发文日期：2026-09-10\n会期：2026年9月22日（周二）\n"
                "报名截止日期：2026年9月15日")
        rows = [(1051, "第九届龙马会计与财务学术研讨会", "学工数据", body, date(2026, 9, 10), None, None, "published")]
        proposal = {"items": [{"id": 1051, "end": "2026-09-22", "basis": "会期：2026年9月22日（周二）", "confidence": "high"}]}
        self.assertEqual([v[1] for v in review.accepted(rows, proposal, day)], [date(2026, 9, 22)])
        # A date the text does not carry is refused, whatever the model says.
        proposal["items"][0]["end"] = "2026-09-30"
        self.assertEqual(review.accepted(rows, proposal, day), [])
        # So is one before the publishing date or after today.
        proposal["items"][0]["end"] = "2026-09-10"
        self.assertTrue(review.accepted(rows, proposal, day))
        proposal["items"][0]["end"] = "2026-12-31"
        self.assertEqual(review.accepted(rows, proposal, day), [])
        # An expiry a reviewer already set is never moved.
        dated = [(1, "t", "学工数据", body, date(2026, 9, 10), date(2026, 9, 15), None, "published")]
        proposal["items"][0]["end"] = "2026-09-22"
        self.assertEqual(review.accepted(dated, proposal, day), [])
        self.assertEqual(review.evidence("没有日期的一行\n会期：2026年9月22日"), ["会期：2026年9月22日"])

    def test_validity_review_reads_year_less_dates_and_terms(self):
        import campus.validity_review as review
        day, filed = date(2026, 12, 17), date(2026, 12, 16)
        # 「征文截止日期为9月1日」: the month and day are in the text, the year comes from the publishing date.
        call = ("“廉洁财经论坛(2026)：新型腐败和隐性腐败的识别与防治研讨会”征文公告\n发文日期：2026-08-06\n"
                "拟于9月24日在京举办研讨会。\n征文截止日期为9月1日。")
        self.assertIn("征文截止日期为9月1日。", review.evidence(call))
        rows = [(1086, "征文公告", "学工数据", call, date(2026, 8, 6), None, None, "published", date(2026, 8, 6))]
        item = {"id": 1086, "end": "2026-09-24", "basis": "拟于9月24日在京举办研讨会", "confidence": "high"}
        self.assertEqual([v[1] for v in review.accepted(rows, {"items": [item]}, day)], [date(2026, 9, 24)])
        # A day the text does not carry, or a year the material cannot mean, is still refused.
        for refused in ("2026-09-30", "2028-09-24"):
            self.assertEqual(review.accepted(rows, {"items": [dict(item, end=refused)]}, day), [])
        # A page without a publishing date takes the year it was filed in.
        nodes = "各位学委好，本学期大学体育课有以下时间节点：\n大学体育3：12月27日23:00截止"
        rows = [(1536, "体育课时间节点", "学工数据", nodes, date(1, 1, 1), None, None, "published", filed)]
        item = {"id": 1536, "end": "2026-12-27", "basis": "大学体育3：12月27日23:00截止", "confidence": "high"}
        self.assertEqual([v[1] for v in review.accepted(rows, {"items": [item]}, day)], [date(2026, 12, 27)])
        # No date, but one school year: 2027届 files in December 2026 and ends with that class in June 2027.
        title = "关于做好2027届本科生毕业实习工作的通知（信息学院转发23级学习委员通知）"
        rows = [(1542, title, "学工数据", "通知正文", date(1, 1, 1), None, None, "published", filed)]
        item = {"id": 1542, "end": "", "scope": "year", "confidence": "medium"}
        self.assertEqual([v[1] for v in review.accepted(rows, {"items": [item]}, day)], [date(2027, 6, 30)])
        rows = [(9, "本学年评奖评优工作安排", "学工数据", "请各班按时提交材料。", date(1, 1, 1), None, None, "published",
                 date(2026, 3, 5))]
        self.assertEqual([v[1] for v in review.accepted(rows, {"items": [dict(item, id=9)]}, day)], [date(2026, 6, 30)])
        # One term: the autumn term filed in December runs into the make-up exams of March.
        rows = [(1524, "信息学院本学期期末考试随堂考试安排通知（学委转发）", "学工数据", "请按时参加考试。",
                 date(1, 1, 1), None, None, "published", filed)]
        self.assertEqual([v[1] for v in review.accepted(rows, {"items": [dict(item, id=1524, scope="term")]}, day)],
                         [date(2027, 3, 31)])
        rows = [(8, "本学期体测安排", "学工数据", "请按时参加。", date(1, 1, 1), None, None, "published", filed.replace(month=4))]
        self.assertEqual([v[1] for v in review.accepted(rows, {"items": [dict(item, id=8, scope="term")]}, day)],
                         [date(2026, 8, 31)])
        # The word itself must be in the material, or the scope is refused whatever the model says.
        rows = [(7, "图书馆开放时间", "办事指引", "每周一至周五 8:00-22:00。", date(1, 1, 1), None, None, "published", filed)]
        self.assertEqual(review.accepted(rows, {"items": [dict(item, id=7, scope="year")]}, day), [])
        self.assertEqual(review.accepted(rows, {"items": [dict(item, id=7, scope="term")]}, day), [])

    def test_archive_library_retention(self):
        import campus.indexing as campus_indexing
        from uuid import uuid4
        knowledge = campus_dify.Knowledge("http://dify/v1", "k", uuid4(), datasets={"过期资料": uuid4()})
        archive = campus_indexing.archive_dataset(knowledge)
        job = dict(state="archived", dataset_id=archive, archived_on=date(2026, 12, 1), active=True, valid=False, category="学工数据")
        self.assertTrue(campus_indexing.wanted(job, knowledge, date(2026, 12, 31)))
        self.assertTrue(campus_indexing.wanted(job, knowledge, date(2027, 12, 1)))
        # One year after archiving the document leaves the library; the directory still knows it.
        self.assertFalse(campus_indexing.wanted(job, knowledge, date(2027, 12, 2)))
        # Not in any other library, and a current version is never wanted there.
        self.assertFalse(campus_indexing.wanted(dict(job, dataset_id=uuid4()), knowledge, date(2026, 12, 31)))
        self.assertFalse(campus_indexing.wanted(dict(job, archived_on=None), knowledge, date(2026, 12, 31)))
        self.assertIsNone(campus_indexing.archive_dataset(campus_dify.Knowledge("http://dify/v1", "k", uuid4())))

    def test_validity_review_workflow(self):
        import yaml
        graph = yaml.safe_load(Path(build_graphs.__file__).with_name("validity-review.app.yaml").read_text(
            encoding="utf-8"))["workflow"]["graph"]
        self.assertEqual(graph, build_graphs.validity_review_graph())
        nodes = {n["id"]: n["data"] for n in graph["nodes"]}
        self.assertEqual(nodes["review"]["type"], "llm")
        namespace = {}
        exec(nodes["normalise"]["code"], namespace)
        fenced = namespace["main"]('```json\n{"items":[{"id":1051,"end":"2026-09-22","basis":"会期","confidence":"high"}]}\n```')
        self.assertEqual(json.loads(fenced["proposal"])["items"][0]["id"], "1051")
        self.assertEqual(json.loads(namespace["main"]("no json")["proposal"]), {"items": []})


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class ArchiveDatabase(unittest.TestCase):
    def test_backfill_visibility_and_retention(self):
        import identity
        import campus.freshness as campus_freshness
        import campus.store as campus_store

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
                archived_on = db.execute("SELECT archived_on FROM campus_versions WHERE id=%s", (vid,)).fetchone()[0]
                self.assertEqual(archived_on, date(2026, 12, 16), "archiving records the day the archive year starts")
                db.execute("UPDATE campus_versions SET audience_roles=ARRAY['teacher'] WHERE id=%s", (vid,))
                self.assertNotIn(vid, campus_store.archive_candidates(db, scope, "行政岗位招聘"))
                self.assertEqual(campus_store.authorized_candidates(db, scope, [vid], archive=True), [])
                campus_freshness.refresh(db, date(2034, 6, 15))
                self.assertEqual(db.execute("SELECT state,archive_terms,archived_on FROM campus_versions WHERE id=%s",
                                            (vid,)).fetchone(), ("withdrawn", None, None))
            finally:
                db.rollback()
