import os
import unittest
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

import campus.dify as campus_dify
import campus.intake as campus_intake
import campus.indexing as campus_indexing
import campus.store as campus_store
import campus.wall_pipeline as wall
import campus.wall_semantics as semantic
from identity import connect


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class WallPipelineTests(unittest.TestCase):
    def test_ranked_snapshot_and_gap_are_real_database_reads(self):
        with connect() as db:
            now = wall.clock() - timedelta(hours=2)
            key = uuid4()
            entries = [{"external_id": f"{i:064x}", "rank": i + 1, "event_day": now.date(),
                        "text": f"实习证明办理的测试记录 {i}"} for i in range(12)]
            data = {"schema_version": 2, "run_id": key, "scope": wall.SCHOOL,
                    "board": "today", "observed_at": now, "limit": 150, "status": "complete", "entries": entries}
            observation = wall.Observation.model_validate(data)
            self.assertFalse(wall.receive(db, observation)["duplicate"])
            self.assertTrue(wall.receive(db, observation)["duplicate"])
            with self.assertRaises(HTTPException) as conflict:
                wall.receive(db, observation.model_copy(update={"limit": 151}))
            self.assertEqual(conflict.exception.status_code, 409)
            failed = observation.model_copy(update={"run_id": uuid4(), "status": "failed",
                                                    "observed_at": now + timedelta(minutes=2), "entries": []})
            wall.receive(db, failed)
            current = observation.model_copy(update={"run_id": uuid4(), "observed_at": now + timedelta(minutes=3)})
            wall.receive(db, current)
            # The same run on a different board has its own rank, receipt, and comparisons.
            wall.receive(db, current.model_copy(update={"board": "week"}))
            with db.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("""
                    SELECT * FROM campus_wall_observations WHERE scope=%s AND board='today' AND run_id=%s
                """, (wall.SCHOOL, current.run_id)).fetchone()
            self.assertNotIn("text", row["entries"][0])
            self.assertEqual(row["raw_entries"][0]["content"], entries[0]["text"])
            self.assertTrue(all("topic" not in entry for entry in row["entries"]))
            row["semantic_state"] = {"tags": [
                {"rank": entry["rank"], "topic": "实习手续", "keywords": ["办理证明"], "summary": "咨询办理手续"}
                for entry in entries
            ], "taxonomy": {"实习手续": "实习证明"}}
            fixed = wall.facts(db, row)
            self.assertEqual(fixed["topics"], {"实习证明": 12})
            by_run = {p["run_id"]: p for p in fixed["points"]}
            self.assertIsNone(by_run[str(key)]["ranks"]["实习证明"])
            self.assertIsNone(by_run[str(failed.run_id)]["counts"]["实习证明"])
            self.assertEqual(by_run[str(current.run_id)]["counts"]["实习证明"], 12)
            self.assertEqual(wall.dashboard(db, wall.SCHOOL, "today", "")["latestObservation"]["run_id"], current.run_id)
            version = wall.catalog(db, row, fixed)
            db.execute("UPDATE campus_wall_observations SET catalog_id=%s WHERE id=%s", (version, row["id"]))
            self.assertEqual(campus_store.allowed_ids(db, {"role": "teacher", "department": "测试学院",
                                                           "position": "", "insights": True}, [version]), {version})
            self.assertFalse(campus_store.allowed_ids(db, {"role": "teacher", "department": "测试学院",
                                                            "position": "", "insights": False}, [version]))
            with self.assertRaises(ValueError):
                wall.validate_result({"summary": "出现了123条事件", "details": {"实习证明": "建议核对资料"}}, fixed)
            db.rollback()

    def test_index_never_ready_stops_polling_and_can_be_retried(self):
        now = wall.clock()
        dataset, other_dataset = uuid4(), uuid4()
        knowledge = campus_dify.Knowledge("http://localhost/v1", "", dataset, "", "", None)
        entries = [wall.Entry(external_id=f"{rank:064x}", rank=rank, event_day=now.date(),
                              text=f"咨询体育场开放时间 {rank}") for rank in range(1, semantic.MIN_EVENTS + 1)]
        snapshot = wall.Observation(schema_version=2, scope=wall.SCHOOL, board="week", run_id=uuid4(),
                                    observed_at=now, limit=150, status="complete", entries=entries)

        def observation_row(db, run_id):
            with db.cursor(row_factory=dict_row) as cursor:
                return cursor.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s", (run_id,)).fetchone()

        with connect() as db:
            previous = snapshot.model_copy(update={"run_id": uuid4(), "observed_at": now - timedelta(minutes=1),
                                                   "entries": entries[:1]})
            wall.receive(db, previous)
            previous_row = observation_row(db, previous.run_id)
            previous_row["semantic_state"] = {"tags": [{"rank": 1, "topic": "体育场开放",
                "keywords": ["开放时间"], "summary": "咨询体育场开放时间"}], "taxonomy": {"体育场开放": "体育场开放"}}
            wall.semantic_step(db, previous_row, "", "")
            wall.receive(db, snapshot)
            row = observation_row(db, snapshot.run_id)
            topic = "体育场开放"
            posts = list(semantic.classify_posts(row["raw_entries"]))
            tags = [{"rank": post["rank"], "topic": topic, "keywords": ["开放时间"],
                     "summary": "咨询体育场开放时间"} for post in posts]
            row["semantic_state"] = {"tags": semantic.tags_from({"posts": tags}, posts), "taxonomy": {topic: topic}}
            wall.semantic_step(db, row, "", "")
            waiting = observation_row(db, snapshot.run_id)
            self.assertEqual(waiting["index_wait_until"], db.execute("SELECT now()+%s", (wall.INDEX_WAIT,)).fetchone()[0])
            catalog_id = waiting["catalog_id"]
            self.assertIsNotNone(catalog_id)
            # Register a genuine index job and leave it unready in the required knowledge base.
            campus_indexing.next_job(db, knowledge)
            ready = db.execute(
                "SELECT ready FROM campus_dify_index WHERE version_id=%s AND dataset_id=%s",
                (catalog_id, dataset)).fetchone()[0]
            self.assertFalse(ready)
            db.execute("""
                INSERT INTO campus_dify_index(dataset_id,version_id,document_id,ready)
                VALUES (%s,%s,%s,true)
            """, (other_dataset, catalog_id, uuid4()))
            self.assertIsNone(wall.next_semantic_observation(db, dataset))
            self.assertIsNone(observation_row(db, snapshot.run_id)["index_timed_out_at"])

            db.execute("UPDATE campus_wall_observations SET index_wait_until=now()-interval '1 second' WHERE id=%s",
                       (waiting["id"],))
            self.assertIsNone(wall.next_semantic_observation(db, dataset))
            expired = observation_row(db, snapshot.run_id)
            self.assertIsNotNone(expired["index_timed_out_at"])
            self.assertEqual(expired["attempts"], 0)
            self.assertFalse(expired["failed"])
            self.assertEqual(expired["semantic_state"], waiting["semantic_state"])
            self.assertIsNone(expired["result"])
            dashboard = wall.dashboard(db, wall.SCHOOL, "week", "")
            self.assertEqual(dashboard["status"], "index_timeout")
            self.assertEqual(dashboard["indexWait"]["runId"], snapshot.run_id)
            self.assertEqual(dashboard["data"]["sourceRunId"], previous.run_id)
            # Make this index job due, with unrelated work deferred in this test transaction.
            db.execute("UPDATE campus_dify_index SET next_attempt=now()+interval '1 minute' WHERE version_id<>%s",
                       (catalog_id,))
            self.assertIsNone(campus_indexing.next_job(db, knowledge))
            with self.assertRaises(HTTPException) as stale:
                wall.retry_index(db, wall.SCHOOL, "week", previous.run_id, dataset)
            self.assertEqual(stale.exception.status_code, 409)
            retry = wall.retry_index(db, wall.SCHOOL, "week", snapshot.run_id, dataset)
            self.assertEqual(retry["deadline"], waiting["index_wait_until"])
            self.assertEqual(campus_indexing.next_job(db, knowledge)["version_id"], catalog_id)
            with self.assertRaises(HTTPException) as repeat:
                wall.retry_index(db, wall.SCHOOL, "week", snapshot.run_id, dataset)
            self.assertEqual(repeat.exception.status_code, 409)
            self.assertIsNone(wall.next_semantic_observation(db, dataset))
            db.execute("UPDATE campus_wall_observations SET index_wait_until=now()-interval '1 second' WHERE id=%s",
                       (waiting["id"],))
            self.assertIsNone(wall.next_semantic_observation(db, dataset))
            self.assertIsNotNone(observation_row(db, snapshot.run_id)["index_timed_out_at"])
            db.execute("""
                UPDATE campus_dify_index SET ready=true,document_id=%s WHERE version_id=%s AND dataset_id=%s
            """, (uuid4(), catalog_id, dataset))
            self.assertIsNone(wall.next_semantic_observation(db, dataset))
            wall.retry_index(db, wall.SCHOOL, "week", snapshot.run_id, dataset)
            self.assertEqual(wall.next_semantic_observation(db, dataset)["id"], waiting["id"])
            admitted = observation_row(db, snapshot.run_id)
            self.assertIsNotNone(admitted["index_admitted_at"])
            self.assertEqual(admitted["semantic_state"], waiting["semantic_state"])
            self.assertEqual(admitted["attempts"], 0)
            db.rollback()

    def test_full_capture_keeps_uncertain_empty_and_duplicate_ranks(self):
        now = wall.clock() - timedelta(minutes=1)
        source = "campus-wall-alumni-circle"
        entry = {"external_id": "a" * 64, "content_hash": "b" * 64, "source": source,
                 "rank": 1, "content": "图书馆延长开放" * 500, "published_at": None,
                 "published_precision": None, "view_count": 5879, "like_count": None,
                 "comment_count": None, "interaction_count": None, "collected_at": now,
                 "extraction_method": "page_text", "confidence": 0.8, "needs_review": True,
                 "flags": ["unreadable_time"], "page_text": {"views": "5879次围观"}, "verified_by": ""}
        verified = dict(entry, published_at=now, published_precision="minute", confidence=1,
                        needs_review=False, flags=[])
        entries = [
            entry,
            dict(entry, rank=2, needs_review=False),
            dict(entry, rank=3, external_id="c" * 64, flags=[]),
            dict(verified, rank=4, content="", external_id="d" * 64),
            dict(verified, rank=5),
            dict(verified, rank=6),
        ]
        entries.extend(dict(verified, rank=rank, external_id=f"{rank:064x}")
                       for rank in range(7, semantic.MIN_EVENTS + 5))
        data = {"schema_version": 3, "run_id": uuid4(), "scope": wall.SCHOOL, "board": "week",
                "observed_at": now, "limit": 150, "status": "complete",
                "entries": entries}
        observation = wall.Observation.model_validate(data)
        with connect() as db:
            wall.receive(db, observation)
            with db.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s",
                                     (observation.run_id,)).fetchone()
            self.assertEqual(row["raw_entries"], observation.model_dump(mode="json")["entries"])
            classified = list(semantic.classify_posts(row["raw_entries"]))
            self.assertEqual([item["rank"] for item in classified], [5, *range(7, semantic.MIN_EVENTS + 5)])
            self.assertEqual(classified[0]["content"], entry["content"])
            topic = "图书馆开放时间"
            tags = [{"rank": item["rank"], "topic": topic, "keywords": ["开放时间"], "summary": "咨询图书馆时间"}
                    for item in classified]
            row["semantic_state"] = {"tags": semantic.tags_from({"posts": tags}, classified)}
            fixed = wall.facts(db, row)
            self.assertEqual(fixed["sample_count"], len(entries))
            self.assertEqual(fixed["classified_count"], semantic.MIN_EVENTS - 1)
            # Use the no-visible-topic publication path and the real upgrade worker.
            row["semantic_state"]["taxonomy"] = {topic: topic}
            wall.semantic_step(db, row, "", "")
            self.assertTrue(wall.create_latest_details(db))
            self.assertFalse(wall.create_latest_details(db))
            records = db.execute("""
                SELECT id,body FROM campus_versions WHERE wall_observation_id=%s ORDER BY id
            """, (row["id"],)).fetchall()
            ids = [item[0] for item in records]
            self.assertTrue(ids)
            self.assertTrue(all(len(body) <= campus_store.MAX_EXCERPT for _, body in records))
            bodies = "\n".join(body for _, body in records)
            self.assertIn("围观5879 点赞未知", bodies)
            self.assertIn("续文", bodies)
            self.assertNotIn("排名 6 ·", bodies)
            self.assertIn("排名 5 ·", bodies)
            self.assertEqual(bodies.count("正文："), len(classified))
            scope = dict(role="teacher", department="信息学院", position="", insights=True)
            self.assertEqual(campus_store.allowed_ids(db, scope, ids), set(ids))
            for denied in [dict(scope, role="student"), dict(scope, insights=False)]:
                self.assertFalse(campus_store.authorized_candidates(db, denied, ids))
                self.assertFalse(campus_store.materials(db, denied, version_ids=ids))
            self.assertEqual(wall.dashboard(db, wall.SCHOOL, "week", "")["data"]["composition"], [])
            import campus.start_checks as campus_start_checks
            self.assertIn(f"明细索引就绪 0/{len(ids)} 份", campus_start_checks.observations(db, uuid4())["week"])
            self.assertEqual(fixed["topics"], {})
            with self.assertRaises(ValueError):
                semantic.tags_from({"posts": [*tags, dict(tags[0], rank=1)]}, classified)
            evidence = [dict(item, topic=topic) for item in classified]
            with self.assertRaises(ValueError):
                semantic.findings_from({"findings": [{"topic": topic, "text": "关注开放时间", "ranks": [1, 5]}]},
                                       evidence, {topic}, {})
            db.rollback()

    def test_review_only_observation_publishes_without_model_or_catalog(self):
        now = wall.clock()
        entry = wall.CapturedEntry(
            external_id="a" * 64, content_hash="b" * 64, source="campus-wall-alumni-circle",
            rank=1, content="待核对的记录", published_at=None, published_precision=None,
            view_count=None, like_count=None, comment_count=None, interaction_count=None,
            collected_at=now, extraction_method="page_text", confidence=0.8, needs_review=True,
            flags=["unreadable_time"], page_text={}, verified_by="")
        observation = wall.Observation(schema_version=3, scope=wall.SCHOOL, board="week",
                                       run_id=uuid4(), observed_at=now, limit=150,
                                       status="complete", entries=[entry])
        with connect() as db:
            wall.receive(db, observation)
            with db.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s",
                                     (observation.run_id,)).fetchone()
            wall.semantic_step(db, row, "", "")
            response = db.execute("""
                SELECT result,catalog_id,semantic_state,info FROM campus_wall_observations WHERE id=%s
            """, (row["id"],)).fetchone()
            result, catalog, state, info = response
            periods = wall.dashboard(db, wall.SCHOOL, "week", "")["periods"]
            self.assertEqual(len(periods), 4)
            self.assertEqual(periods[-1]["start"], (now.date() - timedelta(days=now.weekday())).isoformat())
            self.assertEqual(periods[-1]["data"]["resultId"], row["id"])
            self.assertEqual(result, wall.NO_VISIBLE_TOPICS)
            self.assertIsNone(catalog)
            self.assertNotIn("information_runs", state)
            self.assertNotIn("analysis_runs", state)
            self.assertEqual(info["facts"]["sample_count"], 1)
            self.assertEqual(info["facts"]["classified_count"], 0)
            db.rollback()

    def test_validated_tag_is_reused_with_the_current_rank(self):
        now = wall.clock()
        body = "图书馆延长开放时间"
        original = {"external_id": "a" * 64, "rank": 1, "content": body,
                    "published_at": now.isoformat(), "view_count": 20}
        current = dict(original, rank=7, view_count=200)
        post = list(semantic.classify_posts([current]))[0]
        api_key = "database-test-no-provider"
        namespace = semantic.classification_namespace(os.getenv("DIFY_CHAT_BASE_URL", ""), api_key)
        tag = semantic.tags_from({"posts": [{"rank": 1, "topic": "图书馆服务",
                                            "keywords": ["开放时间"], "summary": "讨论图书馆开放时段"}]},
                                 [original])[0]
        key = semantic.classification_key(namespace, post, body)
        self.assertEqual(key, semantic.classification_key(namespace,
                         list(semantic.classify_posts([original]))[0], body))
        self.assertNotEqual(key, semantic.classification_key(namespace, post, body + "调整"))
        state = {}
        with connect() as db:
            db.execute("""
                INSERT INTO campus_wall_post_tags(scope,cache_key,tag,expires_at)
                VALUES (%s,%s,%s,now()+interval '7 days')
            """, (wall.SCHOOL, key, Jsonb(tag)))
            self.assertEqual(wall.tag_posts(db, wall.SCHOOL, [post], [current], api_key, state),
                             [dict(tag, rank=7)])
            self.assertEqual(state, {"reused_tags": 1})
            db.rollback()

    def test_batch_with_no_displayed_topic_advances_without_analysis(self):
        now = wall.clock()
        visible = "图书馆开放"
        raw = [{"external_id": f"{rank:064x}", "rank": rank, "event_day": now.date(),
                "text": "校园公共议题正文"} for rank in range(1, 27)]
        snapshot = wall.Observation(schema_version=2, scope=wall.SCHOOL, board="today",
                                    run_id=uuid4(), observed_at=now, limit=150, status="complete",
                                    entries=raw)
        tags = [{"rank": rank, "topic": topic, "summary": "讨论校园公共服务", "keywords": []}
                for rank, topic in enumerate(["校内问路"] * 4 + ["校园失物"] * 4 + ["学生座谈"] * 4 + ["社团招新"] * 4 + [visible] * 10, 1)]
        state = {"tags": tags, "taxonomy": {item["topic"]: item["topic"] for item in tags}}
        with connect() as db:
            wall.receive(db, snapshot)
            with db.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s",
                                     (snapshot.run_id,)).fetchone()
            row["semantic_state"] = state
            fixed = wall.facts(db, row)
            self.assertEqual(fixed["topics"], {visible: 10})
            row["info"] = {"facts": fixed}
            wall.semantic_step(db, row, "", "")
            saved = db.execute("SELECT semantic_state FROM campus_wall_observations WHERE id=%s",
                               (row["id"],)).fetchone()[0]
            self.assertEqual(saved["analyzed"], 8)
            wall.semantic_step(db, row, "", "")
            saved = db.execute("SELECT semantic_state FROM campus_wall_observations WHERE id=%s",
                               (row["id"],)).fetchone()[0]
            self.assertEqual(saved["analyzed"], 16)
            self.assertNotIn("analysis_runs", saved)
            db.rollback()

    def test_failure_backoff_resume_and_duplicate_protection(self):
        now = wall.clock()
        snapshot = wall.Observation(schema_version=2, scope=wall.SCHOOL, board="week",
            run_id=uuid4(), observed_at=now, limit=150, status="complete",
            entries=[{"external_id": uuid4().hex + uuid4().hex, "rank": 1,
                      "event_day": now.date(), "text": "图书馆开放时间"}])
        with connect() as db, db.cursor(row_factory=dict_row) as cur:
            wall.receive(db, snapshot)

            def read():
                return cur.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s",
                                   (snapshot.run_id,)).fetchone()

            row = read()
            initial = row["semantic_state"]
            for count, delay in enumerate((30, 60, 120, 300, 600, None), 1):
                before = db.execute("SELECT clock_timestamp()").fetchone()[0]
                wall.record_failure(db, row, "timeout", "posts", None)
                row = read()
                self.assertEqual(row["attempts"], count)
                self.assertEqual(row["failed"], delay is None)
                self.assertEqual(row["semantic_state"], initial)
                if delay:
                    self.assertGreaterEqual(row["next_attempt"], before + timedelta(seconds=delay))
                    self.assertEqual(wall.batch_limit(row), max(1, 8 >> count))
                    self.assertEqual(wall.taxonomy_limit(row), max(5, 40 >> min(count, 3)))
                    with self.assertRaises(HTTPException):
                        wall.retry_analysis(db, wall.SCHOOL, "week", snapshot.run_id)
            status = wall.dashboard(db, wall.SCHOOL, "week", "")
            self.assertEqual(status["status"], "analysis_failed")
            self.assertIsNone(status["analysisRetry"]["nextAttempt"])
            self.assertEqual(status["analysisRetry"]["runId"], snapshot.run_id)
            with self.assertRaises(HTTPException):
                wall.retry_analysis(db, wall.SCHOOL, "today", snapshot.run_id)
            wall.retry_analysis(db, wall.SCHOOL, "week", snapshot.run_id)
            row = read()
            self.assertEqual(row["attempts"], 0)
            self.assertFalse(row["failed"])
            self.assertIsNone(row["analysis_error"])
            self.assertEqual(row["semantic_state"], initial)
            with self.assertRaises(HTTPException) as duplicate:
                wall.retry_analysis(db, wall.SCHOOL, "week", snapshot.run_id)
            self.assertEqual(duplicate.exception.status_code, 409)
            wall.record_failure(db, row, "credentials", "posts", None)
            self.assertTrue(read()["failed"])
            wall.receive(db, snapshot.model_copy(update={"run_id": uuid4()}))
            with self.assertRaises(HTTPException):
                wall.retry_analysis(db, wall.SCHOOL, "week", snapshot.run_id)
            db.rollback()


    def test_multiday_trends_compare_across_days_and_retire_stale_wall_catalogs(self):
        now = wall.clock()
        day1 = now - timedelta(days=3)
        day2 = now - timedelta(days=1)
        old_day = now - timedelta(days=20)

        def make_obs(board, when):
            entries = [{"external_id": f"{rank:064x}", "rank": rank, "event_day": when.date(),
                        "text": f"图书馆开放时间讨论 {rank}"} for rank in range(1, semantic.MIN_EVENTS + 1)]
            return wall.Observation.model_validate({
                "schema_version": 2, "scope": wall.SCHOOL, "board": board,
                "run_id": uuid4(), "observed_at": when, "limit": 150,
                "status": "complete", "entries": entries,
            })

        def tag_state(count):
            topic = "图书馆开放"
            return {
                "tags": [{"rank": r, "topic": topic, "keywords": ["开放时间"], "summary": "讨论开放时间"}
                         for r in range(1, count + 1)],
                "taxonomy": {topic: topic},
            }

        with connect() as db, db.cursor(row_factory=dict_row) as cur:
            def load_row(run_id):
                return cur.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s", (run_id,)).fetchone()

            # Create a 20-day-old snapshot (outside 14-day today window), a simulated-local day1,
            # a real day1, a real day2, and a real today snapshot; plus one week snapshot on another board.
            obs_ancient = make_obs("today", old_day)
            obs_sim = make_obs("today", day1 - timedelta(hours=1))
            obs_d1 = make_obs("today", day1)
            obs_d2 = make_obs("today", day2)
            obs_now = make_obs("today", now)
            obs_week = make_obs("week", now)
            for item in (obs_ancient, obs_sim, obs_d1, obs_d2, obs_now, obs_week):
                wall.receive(db, item)

            # Mark ancient, simulated, day1, day2 as published; day1 & day2 get real catalogs.
            for item, run_tag in ((obs_ancient, "real-old"), (obs_sim, "simulated-local"),
                                  (obs_d1, "real-d1"), (obs_d2, "real-d2")):
                row = load_row(item.run_id)
                row["semantic_state"] = tag_state(semantic.MIN_EVENTS)
                fixed = wall.facts(db, row)
                cat = wall.catalog(db, row, fixed) if item in (obs_d1, obs_d2) else None
                db.execute("UPDATE campus_wall_observations SET semantic_state=%s,catalog_id=%s WHERE id=%s",
                           (Jsonb(row["semantic_state"]), cat, row["id"]))
                wall.publish_result(db, row, {"summary": "测试总览", "details": {"图书馆开放": "测试详情"}, "run_id": run_tag})

            # Publish a week catalog on the other board to ensure retiring today never touches week.
            week_row = load_row(obs_week.run_id)
            week_row["semantic_state"] = tag_state(semantic.MIN_EVENTS)
            week_fixed = wall.facts(db, week_row)
            week_cat = wall.catalog(db, week_row, week_fixed)
            db.execute("UPDATE campus_wall_observations SET semantic_state=%s,catalog_id=%s WHERE id=%s",
                       (Jsonb(week_row["semantic_state"]), week_cat, week_row["id"]))
            wall.publish_result(db, week_row, {"summary": "周榜总览", "details": {"图书馆开放": "周榜详情"}, "run_id": "real-week"})

            # Check multi-day comparability on today's latest snapshot.
            cur_row = load_row(obs_now.run_id)
            cur_row["semantic_state"] = tag_state(semantic.MIN_EVENTS)
            cur_fixed = wall.facts(db, cur_row)
            by_run = {p["run_id"]: p for p in cur_fixed["points"]}
            self.assertFalse(by_run[str(obs_ancient.run_id)]["comparable"])
            self.assertFalse(by_run[str(obs_sim.run_id)]["comparable"])
            self.assertTrue(by_run[str(obs_d1.run_id)]["comparable"])
            self.assertTrue(by_run[str(obs_d2.run_id)]["comparable"])
            self.assertTrue(by_run[str(obs_now.run_id)]["comparable"])

            wall.details.publish(db, load_row(obs_d2.run_id), wall.BOARDS["today"])
            wall.details.publish(db, load_row(obs_week.run_id), wall.BOARDS["week"])
            # Publishing latest today catalog retires day1 & day2 catalogs while keeping latest today & week published.
            cur_cat = wall.catalog(db, cur_row, cur_fixed)
            d1_cat = load_row(obs_d1.run_id)["catalog_id"]
            d2_cat = load_row(obs_d2.run_id)["catalog_id"]
            db.execute("UPDATE campus_wall_observations SET semantic_state=%s,catalog_id=%s WHERE id=%s",
                       (Jsonb(cur_row["semantic_state"]), cur_cat, cur_row["id"]))
            wall.publish_result(db, cur_row, {"summary": "今日总览", "details": {"图书馆开放": "今日详情"}, "run_id": "real-now"})

            info = {"facts": cur_fixed, "information": {"topics": list(cur_fixed["topics"])}}
            db.execute("UPDATE campus_wall_observations SET info=%s WHERE id=%s", (Jsonb(info), cur_row["id"]))
            dashboard = wall.dashboard(db, wall.SCHOOL, "today", "")
            data = dashboard["data"]
            self.assertEqual(len(dashboard["periods"]), 5)
            self.assertEqual(dashboard["periods"][-1]["data"], data)
            self.assertEqual(dashboard["periods"][-1]["start"], now.date().isoformat())
            self.assertEqual(data["summary"], "今日总览")
            self.assertEqual(data["analysisByTopic"]["图书馆开放"], "今日详情")
            self.assertEqual(db.execute("SELECT category FROM campus_versions WHERE id=%s",
                                        (cur_cat,)).fetchone()[0], "校园热点")
            self.assertEqual(data["analysisByTopic"][data["detail"]["topicId"]], data["detail"]["analysis"])
            self.assertEqual(data["composition"][0]["count"], data["trend"][0]["values"][-1])
            self.assertEqual(data["previousCounts"]["图书馆开放"], semantic.MIN_EVENTS)
            self.assertTrue(wall.create_latest_details(db))
            bodies = db.execute("SELECT body FROM campus_versions WHERE wall_observation_id=%s", (cur_row["id"],))
            self.assertIn("议题研判：今日详情", "\n".join(body for body, in bodies))
            states = dict(db.execute(
                "SELECT id,state FROM campus_versions WHERE id = ANY(%s)",
                ([d1_cat, d2_cat, cur_cat, week_cat],),
            ).fetchall())
            self.assertEqual(states[d1_cat], "superseded")
            self.assertEqual(states[d2_cat], "superseded")
            self.assertEqual(states[cur_cat], "published")
            self.assertEqual(states[week_cat], "published")
            owners = db.execute("""
                SELECT DISTINCT wall_observation_id,state FROM campus_versions WHERE wall_observation_id=ANY(%s)
            """, ([load_row(obs_d2.run_id)["id"], week_row["id"]],)).fetchall()
            self.assertEqual(dict(owners), {load_row(obs_d2.run_id)["id"]: "superseded", week_row["id"]: "published"})
            db.rollback()


class WallWorkflowTests(unittest.TestCase):
    def test_sensitive_fields_are_removed_before_indexing(self):
        for text in ("微信：abc_12345", "手机号 138 1234 5678", "邮箱 someone@example.edu.cn",
                     "学号：２０２６１２３４", "宿舍12号楼301室"):
            self.assertIn("（已脱敏）", wall.details.clean(text))
        self.assertEqual(wall.details.clean("报销系统报错 503"), "报销系统报错 503")


    def test_recorded_failures_are_classified_without_returning_provider_text(self):
        for message, category in (("503 Service is too busy", "busy"),
                                  ("request_limit of 500", "limit"),
                                  ("API key required", "credentials")):
            with self.assertRaises(campus_intake.WallWorkflowError) as failure:
                campus_intake.wall_failure(message, "")
            self.assertEqual(failure.exception.category, category)
            self.assertNotIn(message, str(failure.exception))

    def test_partial_completion_cannot_publish(self):
        for status in ("partial-succeeded", "partial_succeeded", "stopped"):
            with self.assertRaises(campus_intake.WallWorkflowError) as failure:
                campus_intake.wall_proposal({"status": status}, "", "503 Service is too busy")
            self.assertEqual(failure.exception.category, "busy")

    def test_evidence_batch_rejects_historical_ranks_and_accepts_full_batch(self):
        topic = "校园日常"
        evidence = [{"rank": rank, "topic": topic, "content": f"校园日常记录 {rank}"}
                    for rank in (10, 11, 12, 13, 14, 15)]
        previous = {topic: {"topic": topic, "text": "前批摘要", "ranks": [1, 5, 8]}}
        # Historical ranks must never appear in current-batch output, neither alone nor mixed.
        for bad_ranks in ([1, 5, 8], [1, 10], [8, 10, 11]):
            with self.assertRaises(ValueError):
                semantic.findings_from(
                    {"findings": [{"topic": topic, "text": "本批延续轻量日常讨论", "ranks": bad_ranks}]},
                    evidence, {topic}, previous,
                )
        # Up to MAX_POSTS valid current-batch ranks are accepted without being squeezed by history.
        validated = semantic.findings_from(
            {"findings": [{"topic": topic, "text": "本批延续轻量日常与求助讨论", "ranks": [15, 10, 13, 11, 12, 14]}]},
            evidence, {topic}, previous,
        )
        self.assertEqual(validated[0]["ranks"], [10, 11, 12, 13, 14, 15])
        ref = semantic.history_reference(previous, {topic})
        self.assertEqual(ref, {topic: {"summary": "前批摘要", "historical_ranks": [1, 5, 8]}})
        merged = semantic.merge_finding(previous[topic], validated[0])
        self.assertEqual(merged["ranks"], [1, 5, 8, 10, 11, 12, 13, 14, 15])
        self.assertEqual(merged["latest_batch_ranks"], [10, 11, 12, 13, 14, 15])

    def test_report_payload_separates_internal_metrics_evidence_and_display_contract(self):
        fixed = {
            "scope": wall.SCHOOL, "board": "today", "board_label": wall.BOARDS["today"],
            "at": "2026-12-14T10:00:00+08:00", "limit": 150, "sample_count": 150,
            "classified_count": 148, "threshold": 10,
            "topics": {"期末复习与考试": 25, "升学与就业": 15},
            "keywords": [{"topic": "期末复习与考试", "label": "复习资料", "count": 12}],
            "points": [{"id": 1, "comparable": True, "counts": {"期末复习与考试": 25, "升学与就业": 15}}],
        }
        findings = {
            "期末复习与考试": {"topic": "期末复习与考试", "text": "关注资料与复习安排", "ranks": [2, 9, 19]},
            "升学与就业": {"topic": "升学与就业", "text": "关注保研与实习路径", "ranks": [8, 16]},
        }
        payload = wall.report_payload(fixed, findings, {"期末复习与考试": 3, "升学与就业": 2})
        self.assertEqual(payload["phase"], "report")
        self.assertEqual(payload["internal_metrics"]["sample_count"], 150)
        self.assertEqual(payload["internal_metrics"]["comparable_snapshots"], 1)
        self.assertEqual(payload["internal_metrics"]["topic_trends"],
                         {"期末复习与考试": "single_snapshot", "升学与就业": "single_snapshot"})
        self.assertEqual(payload["evidence_findings"]["期末复习与考试"]["evidence_ranks"], [2, 9, 19])
        self.assertFalse(payload["display_contract"]["comparable"])
        self.assertEqual(payload["display_contract"]["required_topics"], ["期末复习与考试", "升学与就业"])

        fixed_two = dict(fixed, points=[
            {"id": 1, "comparable": True, "counts": {"期末复习与考试": 18, "升学与就业": 20}},
            {"id": 2, "comparable": True, "counts": {"期末复习与考试": 25, "升学与就业": 15}},
        ])
        payload_two = wall.report_payload(fixed_two, findings, {"期末复习与考试": 3, "升学与就业": 2})
        self.assertTrue(payload_two["display_contract"]["comparable"])
        self.assertEqual(payload_two["internal_metrics"]["topic_trends"],
                         {"期末复习与考试": "rising", "升学与就业": "falling"})

    def test_validate_result_enforces_prose_trend_and_evidence_refs(self):
        fixed = {
            "topics": {"期末复习与考试": 25, "升学与就业": 15},
            "points": [{"id": 1, "comparable": True, "counts": {"期末复习与考试": 25, "升学与就业": 15}}],
        }
        findings = {
            "期末复习与考试": {"topic": "期末复习与考试", "text": "关注复习资料", "ranks": [2, 9, 19]},
            "升学与就业": {"topic": "升学与就业", "text": "关注保研与实习", "ranks": [8, 16]},
        }
        valid = {
            "summary": "本期校园讨论集中在考试备考互助与升学就业路径咨询，建议相关教学与就业部门加强官方指引。",
            "details": {
                "期末复习与考试": "讨论围绕复习资料求助与备考节奏压力展开，建议教务部门核实资料规范并发布清晰答疑渠道。",
                "升学与就业": "讨论围绕保研条件与实习投递反馈展开，建议就业指导与学院联动说明官方政策口径。",
            },
            "trend_assessment": {
                "comparable": False,
                "summary": "当前仅有单次可比观测，暂不对各议题讨论热度给出升降变化结论。",
            },
            "evidence_refs": {"期末复习与考试": [9, 2], "升学与就业": [16, 8]},
        }
        checked = wall.validate_result(valid, fixed, findings)
        self.assertEqual(checked["evidence_refs"], {"期末复习与考试": [2, 9], "升学与就业": [8, 16]})
        self.assertFalse(checked["trend_assessment"]["comparable"])

        # Digits in teacher-facing prose or trend summary remain strictly rejected (never stripped).
        bad_summary = dict(valid, summary="样本共150条，讨论集中在考试复习与升学就业。")
        with self.assertRaises(ValueError):
            wall.validate_result(bad_summary, fixed, findings)
        bad_trend_digit = dict(valid, trend_assessment={"comparable": False, "summary": "仅采集1次，不判断趋势。"})
        with self.assertRaises(ValueError):
            wall.validate_result(bad_trend_digit, fixed, findings)
        # Wrong comparability flag is rejected.
        bad_comparable = dict(valid, trend_assessment={"comparable": True, "summary": "讨论持续走高。"})
        with self.assertRaises(ValueError):
            wall.validate_result(bad_comparable, fixed, findings)
        # Out-of-scope, missing, or boolean evidence_refs are rejected.
        for bad_refs in (
            {"期末复习与考试": [2, 99], "升学与就业": [8]},
            {"期末复习与考试": [2]},
            {"期末复习与考试": [True], "升学与就业": [8]},
            {"期末复习与考试": [], "升学与就业": [8]},
        ):
            with self.assertRaises(ValueError):
                wall.validate_result(dict(valid, evidence_refs=bad_refs), fixed, findings)

    def test_wall_analysis_phase_node_keeps_every_agent_input_under_dify_truncation_limit(self):
        import json
        from dify.apps import build_graphs
        phase_node = next(n for n in build_graphs.wall_analysis_graph()["nodes"] if n["id"] == "phase")
        scope = {}
        exec(phase_node["data"]["code"], scope)
        # Full-load worst case: 100-char scope, 12 max-length (24-char) topics, 24 max-length (20-char) keywords,
        # 12 max-length (160-char) findings, and 4-digit ranks.
        topics = {f"校园公共服务与教学安排议题满载名称示例{i:02d}补齐文字"[:24]: 100 + i
                  for i in range(1, semantic.MAX_TOPICS + 1)}
        topic_list = list(topics)
        keywords = [
            {"topic": topic_list[i % len(topic_list)],
             "label": f"校园高频关键词满载测试样本标签名称{i:02d}"[:20],
             "count": 1200 + i}
            for i in range(24)
        ]
        findings = {
            topic: {"topic": topic, "text": ("讨论聚焦校园公共服务、教学安排与生活保障的实务细节与核实诉求，" * 6)[:160],
                    "ranks": list(range(1900 + i, 1920 + i))}
            for i, topic in enumerate(topics, 1)
        }
        fixed = {
            "scope": "中" * 100, "board": "today", "board_label": wall.BOARDS["today"],
            "at": "2026-12-14T10:00:00.123456+08:00", "limit": 2000, "sample_count": 2000,
            "classified_count": 2000, "threshold": 10, "topics": topics, "keywords": keywords,
            "points": [{"id": 1, "comparable": True, "counts": topics}],
        }
        payload = wall.report_payload(fixed, findings, {topic: 19 for topic in topics})
        # Confirm that unsplit internal_metrics would indeed have exceeded Dify's 2000-char cap.
        self.assertGreater(len(json.dumps(payload["internal_metrics"], ensure_ascii=False)), 2000)

        platform_parts = wall.split_report_inputs(payload)
        outputs = scope["main"](json.dumps(payload, ensure_ascii=False))
        self.assertEqual(outputs["phase"], "report")
        for key, value in outputs.items():
            self.assertLessEqual(len(value), wall.REPORT_REF_LIMIT,
                                 f"{key} exceeded {wall.REPORT_REF_LIMIT}-char guard: {len(value)}")
        for key, value in platform_parts.items():
            self.assertEqual(outputs[key], value)
        # Reassembling split metrics + keywords and split evidence is completely lossless.
        metrics_out = json.loads(outputs["internal_metrics"])
        self.assertEqual(metrics_out["topic_counts"], topics)
        self.assertEqual(len(metrics_out["topic_trends"]), semantic.MAX_TOPICS)
        rebuilt_keywords = json.loads(outputs["keywords_part_1"]) + json.loads(outputs["keywords_part_2"])
        self.assertEqual(rebuilt_keywords, keywords)
        merged = {}
        for part in ("evidence_part_1", "evidence_part_2", "evidence_part_3"):
            merged.update(json.loads(outputs[part]))
        self.assertEqual(set(merged), set(topics))
        for topic, entry in merged.items():
            self.assertLessEqual(len(entry["evidence_ranks"]), 8)
            self.assertTrue(set(entry["evidence_ranks"]) <= set(findings[topic]["ranks"]))

        # Fail-closed length check rejects an oversized slice instead of letting Dify truncate silently.
        oversized = dict(payload, internal_metrics=dict(payload["internal_metrics"], scope="超" * 2000))
        with self.assertRaises(ValueError):
            wall.split_report_inputs(oversized)
        with self.assertRaises(ValueError):
            scope["main"](json.dumps(oversized, ensure_ascii=False))

    def test_v3_observation_requires_observed_at_to_match_extraction_time(self):
        from pydantic import ValidationError
        collected = wall.clock() - timedelta(days=3)
        entry = {
            "external_id": "a" * 64, "content_hash": "b" * 64, "source": "campus-wall-alumni-circle",
            "rank": 1, "content": "测试帖子", "published_at": collected, "published_precision": "minute",
            "view_count": 10, "like_count": 1, "comment_count": 0, "interaction_count": 0,
            "collected_at": collected, "extraction_method": "page_text", "confidence": 1.0,
            "needs_review": False, "flags": [], "page_text": {}, "verified_by": "",
        }
        # Replaying a 3-day-old capture under today's analysis timestamp must be rejected.
        with self.assertRaises(ValidationError):
            wall.Observation.model_validate({
                "schema_version": 3, "scope": wall.SCHOOL, "board": "today",
                "run_id": uuid4(), "observed_at": wall.clock(), "limit": 150,
                "status": "complete", "entries": [entry],
            })
        # Matching the real extraction timestamp succeeds.
        ok = wall.Observation.model_validate({
            "schema_version": 3, "scope": wall.SCHOOL, "board": "today",
            "run_id": uuid4(), "observed_at": collected + timedelta(seconds=30), "limit": 150,
            "status": "complete", "entries": [entry],
        })
        self.assertEqual(ok.board, "today")
