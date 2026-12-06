"""Retrieval against a scripted Dify: what is requested, what is kept, in which order, and what the model receives.

Run inside the app container of a Compose stack (needs only its PostgreSQL):
    docker compose exec -T app python -m unittest discover -s tests/python -v
These are fakes. A pass shows the platform's own logic, not the behaviour of a real Dify or a real model.
Everything here is fictional.
"""
import json
import os
import subprocess
import sys
import unittest

import support
from fakes import score_by_title


class Retrieval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        support.fresh_database()
        support.initialize()
        support.register_source()
        cls.dify = support.fake_dify()
        cls.model = support.fake_model({"answer": "测试回答", "citations": [1]})
        support.configure(cls.dify, cls.model, min_score="0.1")

    @classmethod
    def tearDownClass(cls):
        cls.dify.stop()
        cls.model.stop()

    def publish(self, *entries):
        support.stage_and_publish(list(entries))
        self.dify.requests.clear()
        self.assertEqual(len(entries), len({entry["document"] for entry in entries}))
        return entries

    def ask(self, question, *entries, scope=support.STUDENT):
        """Evidence titles and rows for the given documents. Tests share one database, so other documents are left out."""
        if len(entries) == 1:
            rows = support.evidence(scope, question, document=entries[0]["document"])
        else:
            documents = {entry["document"] for entry in entries}
            rows = [row for row in support.evidence(scope, question) if row["document"] in documents]
        return [row["title"] for row in rows], rows

    def remote(self, entry):
        """The scripted Dify's document of a material, found through the marker the platform recorded."""
        markers = set(support.markers(entry["document"]))
        return next(doc for doc in self.dify.documents.values() if doc["metadata"].get("ssap_version") in markers)

    def test_filter_travels_inside_retrieval_model_and_covers_exactly_the_authorized_version(self):
        entry, = self.publish(support.material(support.unique("filter"), "青禾大学筛选检查资料", "正文甲"))
        self.dify.scorer = score_by_title({"筛选检查": {"青禾大学筛选检查资料": 0.9}})
        self.assertEqual(self.ask("筛选检查", entry)[0], ["青禾大学筛选检查资料"])
        requests = support.retrieve_requests(self.dify)
        self.assertEqual(len(requests), 1)
        model = requests[0]["retrieval_model"]
        # Dify ignores a filter placed anywhere else, so it has to sit inside retrieval_model.
        self.assertNotIn("metadata_filtering_conditions", requests[0])
        conditions = model["metadata_filtering_conditions"]["conditions"]
        self.assertEqual([(c["name"], c["comparison_operator"]) for c in conditions], [("ssap_version", "is")])
        self.assertEqual(model["metadata_filtering_conditions"]["logical_operator"], "or")
        self.assertEqual((model["search_method"], model["reranking_mode"]), ("hybrid_search", "reranking_model"))
        self.assertEqual({c["value"] for c in conditions}, set(support.markers(entry["document"])))

    def test_staff_marker_is_never_requested_and_staff_text_never_reaches_the_model(self):
        note = support.material(support.unique("staff-note"), "青禾大学辅导员谈心谈话记录工作提示",
                                "仅限辅导员的内部工作提示：记录须在三个工作日内录入学生工作系统。", keywords=("谈心谈话",),
                                category="工作资料", roles=("teacher",), position="辅导员")
        public = support.material(support.unique("public"), "青禾大学学生请假管理办法", "学生请假三天以内由辅导员审批。",
                                  roles=("student", "teacher"))
        self.publish(note, public)
        staff_markers = set(support.markers(note["document"]))
        # The staff note would win on score. It must never take part: not in the request, the evidence, or the model input.
        question = "谈心谈话记录多久录入"
        self.dify.scorer = score_by_title({question: {"青禾大学辅导员谈心谈话记录工作提示": 0.99, "青禾大学学生请假管理办法": 0.5}})
        self.model.requests.clear()
        titles, student_rows = self.ask(question, note, public)
        self.assertEqual(titles, ["青禾大学学生请假管理办法"])
        for markers in support.requested_markers(self.dify):
            self.assertFalse(markers & staff_markers, "a student request carried a staff-only marker")
        import campus_ai
        result = campus_ai.answer(question, support.STUDENT, student_rows)
        sent = json.loads(self.model.requests[-1]["messages"][1]["content"])
        self.assertEqual([item["title"] for item in sent["evidence"]], ["青禾大学学生请假管理办法"])
        self.assertEqual([source["document"] for source in result["sources"]], [public["document"]])
        self.assertNotIn("内部工作提示", json.dumps(sent, ensure_ascii=False))
        # A counselor is allowed the note: its marker is requested and the note comes first.
        titles, _ = self.ask(question, note, public, scope=support.COUNSELOR)
        self.assertEqual(titles, ["青禾大学辅导员谈心谈话记录工作提示", "青禾大学学生请假管理办法"])
        self.assertTrue(any(staff_markers <= markers for markers in support.requested_markers(self.dify)))

    def test_order_follows_rerank_score_threshold_drops_low_scores_and_four_documents_are_returned(self):
        entries = self.publish(*[support.material(support.unique(f"rank{i}"), f"青禾大学评分资料{t}", f"正文{t}")
                                 for i, t in enumerate("甲乙丙丁戊己")])
        titles = [f"青禾大学评分资料{t}" for t in "甲乙丙丁戊己"]
        self.dify.scorer = score_by_title({"评分": dict(zip(titles, [0.9, 0.42, 0.15, 0.09, 0.03, 0.01]))})
        self.assertEqual(self.ask("评分", *entries)[0], titles[:3], "0.09 is below the floor of 0.1")
        self.dify.scorer = score_by_title({"评分": dict(zip(titles, [0.9, 0.85, 0.8, 0.75, 0.7, 0.65]))})
        self.assertEqual(self.ask("评分", *entries)[0], titles[:4], "at most four documents")
        self.dify.scorer = score_by_title({"评分": {}})  # nothing relevant: refuse instead of listing the nearest
        self.assertEqual(self.ask("评分", *entries)[0], [])

    def test_near_scores_prefer_the_document_whose_keyword_the_question_contains(self):
        # A Chinese question about a programme whose guide is written in English. The funding rule and the buddy
        # programme score as high as the guide; the question contains the guide's own keyword 「境外交流」.
        funding = support.material(support.unique("funding"), "青禾大学学生赴境外交流资助办法", "资助申请须提交申请表。",
                                   keywords=("境外交流资助", "交流资助", "资助申请"))
        buddy = support.material(support.unique("buddy"), "青禾大学国际学生伙伴项目说明", "与来华交换的国际学生结对。",
                                 keywords=("国际学生伙伴", "伙伴项目"))
        guide = support.material(support.unique("guide"), "Exchange Programme Application Guide", "Submit the application form online.",
                                 keywords=("exchange programme", "交换生", "交换生项目", "境外交流", "国际处"))
        self.publish(funding, buddy, guide)
        question = "境外交流项目怎么申请"
        self.dify.scorer = score_by_title({question: {"青禾大学学生赴境外交流资助办法": 0.964, "青禾大学国际学生伙伴项目说明": 0.950,
                                               "Exchange Programme Application Guide": 0.936}})
        titles, rows = self.ask(question, funding, buddy, guide)
        self.assertEqual(titles, ["Exchange Programme Application Guide", "青禾大学学生赴境外交流资助办法", "青禾大学国际学生伙伴项目说明"])
        self.assertEqual((rows[0]["document"], rows[0]["excerpt"]),
                         (guide["document"], "Exchange Programme Application Guide\n\nSubmit the application form online."))
        # The keyword is recognised with spaces removed and whatever letter case.
        question = "how do I apply for the Exchange   Programme?"
        self.dify.scorer = score_by_title({question: {"青禾大学学生赴境外交流资助办法": 0.80, "Exchange Programme Application Guide": 0.77}})
        self.assertEqual(self.ask(question, funding, buddy, guide)[0][0], "Exchange Programme Application Guide")

    def test_trusted_keyword_needs_a_rerank_model_a_close_score_and_three_characters(self):
        first = support.material(support.unique("clear-first"), "青禾大学首选资料", "正文", keywords=("交换生",))
        second = support.material(support.unique("clear-second"), "青禾大学备选资料", "正文")
        short = support.material(support.unique("short"), "青禾大学短词资料", "正文", keywords=("考试",))
        plain = support.material(support.unique("plain"), "青禾大学无词资料", "正文")
        self.publish(first, second, short, plain)
        question = "交换生申请要交什么"
        self.dify.scorer = score_by_title({question: {"青禾大学首选资料": 0.90, "青禾大学备选资料": 0.80}})
        self.assertEqual(self.ask(question, first, second)[0], ["青禾大学首选资料", "青禾大学备选资料"])
        self.dify.scorer = score_by_title({question: {"青禾大学首选资料": 0.70, "青禾大学备选资料": 0.80}})
        self.assertEqual(self.ask(question, first, second)[0][0], "青禾大学备选资料", "a clear gap keeps the score order")
        self.dify.scorer = score_by_title({"期末考试带什么": {"青禾大学短词资料": 0.49, "青禾大学无词资料": 0.46}})
        self.assertEqual(self.ask("期末考试带什么", short, plain)[0], ["青禾大学短词资料", "青禾大学无词资料"],
                         "two characters are too common to be trusted")
        # Without a rerank model the scores are Dify's weighted values, which are not on one scale: left in that order.
        os.environ.update({"DIFY_RERANK_PROVIDER": "", "DIFY_RERANK_MODEL": ""})
        try:
            self.dify.scorer = score_by_title({question: {"青禾大学首选资料": 1.34, "青禾大学备选资料": 1.36}})
            before = len(support.retrieve_requests(self.dify))
            self.assertEqual(self.ask(question, first, second)[0], ["青禾大学备选资料", "青禾大学首选资料"])
            self.assertEqual(support.retrieve_requests(self.dify)[before]["retrieval_model"]["reranking_mode"], "weighted_score")
        finally:
            support.configure(self.dify, self.model)

    def test_record_with_another_marker_or_document_is_rejected(self):
        entry, = self.publish(support.material(support.unique("marker"), "青禾大学标记检查资料", "正文"))
        self.dify.scorer = score_by_title({"标记检查资料": {"青禾大学标记检查资料": 0.9}})
        remote = self.remote(entry)
        marker = remote["metadata"]["ssap_version"]

        def rewrite(change):
            return lambda records: [dict(record, segment=dict(record["segment"], document=dict(
                record["segment"]["document"], doc_metadata=dict(change(record["segment"]["document"]["doc_metadata"])))))
                for record in records]
        # A record whose version marker is not the one the platform recorded must stop the answer, not pass silently.
        self.dify.transform = rewrite(lambda metadata: dict(metadata, ssap_version="not-the-local-marker"))
        try:
            with self.assertRaisesRegex(Exception, "版本标记不匹配"):
                support.evidence(support.STUDENT, "标记检查资料", document=entry["document"])
        finally:
            self.dify.transform = None
        # A record of a document outside the request is dropped even when its marker looks right.
        foreign = {"segment": {"document_id": "someone-elses-document", "content": "越权资料正文", "sign_content": None,
                               "document": {"id": "someone-elses-document", "name": "ssap-other",
                                            "doc_metadata": {"ssap_version": marker}}},
                   "score": 0.99}
        self.dify.transform = lambda records: [json.loads(json.dumps(foreign))] + records
        try:
            titles, rows = self.ask("标记检查资料", entry)
        finally:
            self.dify.transform = None
        self.assertEqual(titles, ["青禾大学标记检查资料"])
        self.assertNotIn("越权资料正文", json.dumps(rows, ensure_ascii=False, default=str))

    def test_withdraw_stops_retrieval_at_once_and_then_deletes_the_remote_document(self):
        entry, = self.publish(support.material(support.unique("withdraw"), "青禾大学撤回检查资料", "撤回前可见的正文"))
        self.dify.scorer = score_by_title({"撤回检查": {"青禾大学撤回检查资料": 0.9}})
        self.assertEqual(self.ask("撤回检查", entry)[0], ["青禾大学撤回检查资料"])
        remote, markers = self.remote(entry), set(support.markers(entry["document"]))
        subprocess.run([sys.executable, "campus_operations.py", "--operator", "python-test", "withdraw", entry["document"]],
                       check=True, capture_output=True, cwd=support.ROOT)
        self.dify.requests.clear()
        self.assertEqual(self.ask("撤回检查", entry)[0], [])
        # A withdrawn version is not looked up at the remote side any more; the deletion follows in the worker.
        self.assertFalse(any(markers & requested for requested in support.requested_markers(self.dify)))
        support.run_index_loop(lambda: remote["id"] not in self.dify.documents)
        self.assertTrue(any(method == "DELETE" and remote["id"] in path for method, path, _ in self.dify.requests))

    def test_new_version_replaces_the_old_marker_and_only_the_new_version_is_cited(self):
        first = support.material(support.unique("version"), "青禾大学换版检查资料", "第一版：到教学办公室提交纸质申请表。")
        self.publish(first)
        old_remote = self.remote(first)
        second = dict(first, version="v2", title="青禾大学换版检查资料（修订）", body="第二版：改为在线提交申请。")
        self.publish(second)
        self.dify.scorer = score_by_title({"换版检查": {"青禾大学换版检查资料（修订）": 0.9, "青禾大学换版检查资料": 0.9}})
        titles, rows = self.ask("换版检查", first, second)
        self.assertEqual([(row["document"], row["version"]) for row in rows], [(first["document"], "v2")])
        self.assertEqual(titles, ["青禾大学换版检查资料（修订）"])
        self.assertIn("在线提交", rows[0]["excerpt"])
        self.assertNotIn("纸质申请表", json.dumps(rows, ensure_ascii=False, default=str))
        # The old version stopped being cited with the switch; its remote document is removed by the worker afterwards.
        support.run_index_loop(lambda: old_remote["id"] not in self.dify.documents)
        self.assertEqual(support.markers(first["document"]), support.markers(first["document"])[:1])
        self.assertNotEqual(support.markers(first["document"]), [old_remote["metadata"]["ssap_version"]])

    def test_title_only_segment_is_not_shown_in_place_of_the_text(self):
        # Dify indexes the title of a longer document as a segment of its own. That segment may score highest and
        # is what the document is found by, but as an excerpt it tells the reader nothing.
        padding = "资格说明。" * 100
        entry, = self.publish(support.material(
            support.unique("long"), "Exchange Programme Application Guide",
            f"1. Eligibility\n{padding}\n2. Application materials\nSubmit the online application form.\n4. Next steps\nSign the agreement."))
        remote = self.remote(entry)
        self.assertEqual(len(remote["segments"]), 4)
        self.assertEqual(remote["segments"][0], "Exchange Programme Application Guide")
        self.dify.scorer = score_by_title({"交换生申请要交什么": {"Exchange Programme Application Guide": 0.5}})
        scores = {"Exchange Programme Application Guide": 0.9, "2. Application materials\nSubmit the online application form.\n4. Next steps\nSign the agreement.": 0.5}
        self.dify.segment_scorer = lambda query, document, unit: scores.get(unit, 0.4 if unit.startswith("1. Eligibility") else None)
        titles, rows = self.ask("交换生申请要交什么", entry)
        self.assertEqual(titles, ["Exchange Programme Application Guide"])
        self.assertTrue(rows[0]["excerpt"].startswith("2. Application materials\nSubmit the online application form."))
        self.assertNotIn("\n…\nExchange Programme Application Guide", rows[0]["excerpt"])
        # When only the title matched, it is shown rather than an empty excerpt.
        self.dify.segment_scorer = lambda query, document, unit: 0.9 if unit == "Exchange Programme Application Guide" else None
        self.assertEqual(self.ask("交换生申请要交什么", entry)[1][0]["excerpt"], "Exchange Programme Application Guide")
        self.dify.segment_scorer = None

    def test_model_gets_a_short_first_document_whole_and_long_documents_as_passages(self):
        import campus_ai
        short = support.material(support.unique("whole"), "青禾大学首位资料", "开头。\n\n材料清单：申请表、成绩单、推荐信。\n\n结尾。")
        other = support.material(support.unique("other"), "青禾大学次位资料", "次位资料的正文。")
        self.publish(short, other)
        self.dify.scorer = score_by_title({"材料清单": {"青禾大学首位资料": 0.9, "青禾大学次位资料": 0.5}})
        titles, rows = self.ask("材料清单", short, other)
        self.assertEqual(titles, ["青禾大学首位资料", "青禾大学次位资料"])
        self.model.requests.clear()
        campus_ai.answer("材料清单", support.STUDENT, rows)
        sent = json.loads(self.model.requests[-1]["messages"][1]["content"])["evidence"]
        self.assertEqual([item["content"] for item in sent], [short["body"], "青禾大学次位资料\n\n次位资料的正文。"])
        # A first document too long to be handed over whole goes as the retrieved passages.
        long = support.material(support.unique("longest"), "青禾大学长篇首位资料",
                                "\n".join(f"第{i}条 长篇资料的内容说明，用于测试。" for i in range(600)))
        self.publish(long)
        self.dify.scorer = score_by_title({"长篇": {"青禾大学长篇首位资料": 0.95, "青禾大学首位资料": 0.5}})
        titles, rows = self.ask("长篇", long, short)
        self.assertEqual(titles[0], "青禾大学长篇首位资料")
        self.model.requests.clear()
        campus_ai.answer("长篇", support.STUDENT, rows)
        sent = json.loads(self.model.requests[-1]["messages"][1]["content"])["evidence"]
        self.assertIn("\n…\n", sent[0]["content"])
        self.assertLess(len(sent[0]["content"]), 1100)

    def test_batches_of_fifty_are_merged_by_score_not_by_batch_order(self):
        entries = self.publish(*[support.material(support.unique(f"batch{i:02d}"), f"青禾大学分批资料{i:02d}", f"正文{i:02d}")
                                 for i in range(52)])
        scores = {f"青禾大学分批资料{i:02d}": (0.91 if i == 51 else 0.9 if i < 3 else 0.02) for i in range(52)}
        self.dify.scorer = score_by_title({"分批": scores})
        titles, rows = self.ask("分批", *entries)
        markers = support.requested_markers(self.dify)
        self.assertEqual([len(group) for group in markers], [50, 2])
        self.assertEqual(len(set().union(*markers)), 52)
        # 资料51 was indexed last, so it is only in the second batch; it must still come first.
        # Equal scores keep the order of the merge: the newest version first.
        self.assertEqual(titles, [f"青禾大学分批资料{i:02d}" for i in (51, 2, 1, 0)])

    def test_dify_failure_is_an_actionable_error_without_response_bodies(self):
        self.publish(support.material(support.unique("outage"), "青禾大学故障检查资料", "正文"))
        self.dify.failure = True
        try:
            with self.assertRaises(Exception) as caught:
                support.evidence(support.STUDENT, "故障检查资料")
        finally:
            self.dify.failure = False
        self.assertEqual(type(caught.exception).__name__, "KnowledgeError")
        self.assertNotIn("test-key", str(caught.exception))
        self.assertIn("retrieve", str(caught.exception))

    def test_failed_indexing_of_a_new_version_keeps_the_old_one_and_publishes_after_recovery(self):
        import campus_operations
        import identity
        first = support.material(support.unique("outage-version"), "青禾大学故障换版资料", "第一版正文。")
        self.publish(first)
        second = dict(first, version="v2", title="青禾大学故障换版资料（修订）", body="第二版正文。")
        with identity.connect() as db:
            campus_operations.stage(db, campus_operations.Material.model_validate(second))
            campus_operations.publish(db, second["document"], second["version"], "python-test")
        self.dify.failure = True
        support.run_index_loop(lambda: any(row[5] for row in support.index_state([second])))
        states = {row[1]: row for row in support.index_state([first, second])}
        self.assertEqual((states["v1"][2], states["v2"][2], states["v2"][4], bool(states["v2"][5])),
                         ("published", "pending", "python-test", True), "the new version must not go live on its own")
        self.dify.failure = False
        self.dify.scorer = score_by_title({"故障换版": {"青禾大学故障换版资料": 0.9, "青禾大学故障换版资料（修订）": 0.9}})
        self.assertEqual([row["version"] for row in self.ask("故障换版", first, second)[1]], ["v1"])
        support.due_now()
        support.run_index_loop(lambda: support.published([second]))
        self.assertEqual([row["version"] for row in self.ask("故障换版", first, second)[1]], ["v2"])


if __name__ == "__main__":
    unittest.main()
