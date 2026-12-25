"""Directory boundary checks and transactional PostgreSQL queue integration."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

import campus.crawler as crawler
import campus.intake as campus_intake
import campus.oa as campus_oa
import campus.operations as campus_operations
import campus.store as campus_store
import campus.tasks as campus_tasks
import identity


class NoCommit:
    """The connection a test owns, with its commits swallowed: everything rolls back at the end."""

    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def cursor(self, *args, **options):
        return self._db.cursor(*args, **options)

    def commit(self):
        pass


class DirectoryRules(unittest.TestCase):
    def test_normalization(self):
        root = crawler.directory('https://SSAP.cyberpioneer.club/staff')
        self.assertEqual(root, 'https://ssap.cyberpioneer.club/staff')
        child = crawler.canonical(root + '/./materials?view=submit#top')
        self.assertEqual(child, root + '/materials?view=submit')
        self.assertTrue(crawler.in_scope(child, root))
        self.assertTrue(crawler.in_scope(child, root + '/'))
        self.assertFalse(crawler.in_scope(crawler.canonical(root + '/%2e%2e/'), root))
        self.assertFalse(crawler.in_scope(crawler.canonical(root + '-private/'), root))
        endpoint = 'https://oa.cufe.edu.cn/seeyon/bulData.do?method=bulIndex'
        self.assertEqual(crawler.directory(endpoint), endpoint)
        self.assertTrue(crawler.in_scope(endpoint + '&page=2', endpoint))
        self.assertFalse(crawler.in_scope('https://oa.cufe.edu.cn/seeyon/', endpoint))

    def test_only_a_service_outage_pauses_the_task(self):
        outage = HTTPException(503, {"code": "service_unreachable",
                                     "message": "资料整理服务连接失败或返回格式无效"})
        self.assertTrue(campus_tasks.service_outage(outage))
        self.assertTrue(campus_tasks.service_outage(
            HTTPException(503, {"code": "service_unreachable", "message": "未配置资料整理服务"})))
        # One page the workflow could not finish is a row's failure, not an outage of the service.
        self.assertFalse(campus_tasks.service_outage(
            HTTPException(503, {"code": "service_unreachable", "message": "资料整理服务未能完成工作流"})))
        self.assertFalse(campus_tasks.service_outage(
            HTTPException(422, {"code": "material_rejected", "message": "正文无法读取"})))
        self.assertFalse(campus_tasks.service_outage(HTTPException(503, "资料整理服务不可用")))

    def test_invalid_addresses(self):
        for address in ('file:///', 'https://localhost/', 'https://user@ssap.cyberpioneer.club/',
                        'https://ssap.cyberpioneer.club/staff/%252e%252e/', 'https://ssap.cyberpioneer.club/?token='):
            with self.assertRaises(ValueError):
                crawler.directory(address)
        # Private addresses are collected like public ones: a campus publishes its sites on them.
        self.assertEqual(crawler.resolve('10.13.60.4'), '10.13.60.4')
        self.assertEqual(crawler.resolve('::1'), '::1')


@unittest.skipUnless(os.getenv('DATABASE_URL'), 'requires PostgreSQL')
class DirectoryQueue(unittest.TestCase):
    def test_scope_progress_and_resume(self):
        with identity.connect() as db:
            try:
                department = uuid4().hex
                source = uuid4().hex
                account = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                db.execute("""INSERT INTO identity_spaces(account_id,role,department,insights)
                            VALUES (%s,'teacher',%s,true)""", (account, department))
                profile = campus_store.profile(db, dict(account_id=account, role='teacher'))
                origin = 'https://ssap.cyberpioneer.club'
                campus_operations.register(db, campus_operations.Source(key=source, name='智绘学工',
                    kind='人工补充', owner='智绘学工', homepage=origin, department=department, cadence='每日'))
                item = campus_tasks.Directory(root=origin+'/staff/', source_id=source)
                with self.assertRaises(HTTPException) as denied:
                    campus_tasks.create(db, account, item, origin)
                self.assertEqual(denied.exception.status_code, 403)
                db.execute('INSERT INTO material_review_grants(account_id,department) VALUES (%s,%s)',
                           (account, department))
                job = campus_tasks.create(db, account, item, origin)['id']
                # The libraries as they were before this collection are kept as a point to return to.
                self.assertEqual(db.execute('SELECT count(*) FROM knowledge_checkpoints WHERE note=%s',
                                            (item.root,)).fetchone()[0], 1)
                expanded = campus_tasks.Directory(root=item.root, source_id=source, depth=0,
                                                  page_limit=0, daily=True)
                second = campus_tasks.create(db, account, expanded, origin, manual_review=True)['id']
                third = campus_tasks.create(db, account, item, origin)['id']
                self.assertEqual(len({job, second, third}), 3)
                campus_tasks.control(db, account, third, 'cancel')
                original = campus_tasks.queue(db, profile, job)
                repeated = campus_tasks.queue(db, profile, second)
                self.assertNotEqual(original['pages'][0]['id'], repeated['pages'][0]['id'])
                rows = {entry['id']: entry for entry in repeated['items'] if entry['kind'] == '信息采集'}
                self.assertEqual(set(rows), {job, second})
                self.assertEqual((rows[job]['depth'], rows[job]['page_limit'], rows[job]['daily']),
                                 (item.depth, item.page_limit, False))
                self.assertEqual((rows[second]['depth'], rows[second]['page_limit'], rows[second]['daily']),
                                 (0, 0, True))
                for action, state in [('pause','paused'), ('resume','queued')]:
                    campus_tasks.control(db, account, job, action)
                    result = campus_tasks.queue(db, profile, job)
                    self.assertEqual(result['pages'][0]['url'], item.root)
                    states = {entry['id']: entry['state'] for entry in result['items'] if entry['kind'] == '信息采集'}
                    self.assertEqual(states, {job: state, second: 'queued'})
                db.execute('DELETE FROM material_review_grants WHERE account_id=%s', (account,))
                self.assertEqual(campus_tasks.queue(db, profile, job)['pages'], [])
                with self.assertRaises(HTTPException) as missing:
                    campus_tasks.control(db, account, job, 'pause')
                self.assertEqual(missing.exception.status_code, 404)
            finally:
                db.rollback()

    def test_a_read_page_reaches_the_information_workflow(self):
        """The last step of reading a page hands it to the information workflow. A notice page is
        one text (only a file's text may come back in volumes); nothing before the workflow call
        may depend on a name only the attachment path defines (2026-12-22: the first notice page
        of three collections paused the task with 「处理异常」 for exactly that reason)."""
        reached = []

        def workflow(intake):
            reached.append(intake["document"])
            raise StopIteration("the test stops at the workflow call")

        # A news article the crawler recognises (a marked body inside the page, with its date).
        prose = ''.join(f'<p>各学院须在第{index}周前完成期中教学检查的部署与安排，并将结果报送教务处。</p>'
                        for index in range(1, 7))
        page_html = ('<!DOCTYPE html><html><head><meta charset="utf-8"><title>关于期中教学检查安排的通知</title></head><body>'
                     '<div class="show"><h2 align="center">关于期中教学检查安排的通知</h2>'
                     '<p class="sTime"><span>发布时间 ：2026年12月01日</span><span>来源 ：教务处</span></p>'
                     f'<div id="vsb_content_4" class="con"><div class="v_news_content">{prose}</div></div></div>'
                     '</body></html>').encode()
        with identity.connect() as db, \
                patch.object(campus_tasks, 'fetch_for_job', return_value=(page_html, 'https://ssap.example.edu/x.htm')), \
                patch.object(campus_intake, 'run_workflow', workflow), \
                patch.dict(os.environ, {'DIFY_INGEST_WORKFLOW_KEY': 'test', 'DIFY_CHAT_BASE_URL': 'http://dify.invalid/v1'}):
            try:
                department = uuid4().hex
                source = uuid4().hex
                account = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                db.execute("""INSERT INTO identity_spaces(account_id,role,department,insights)
                            VALUES (%s,'teacher',%s,true)""", (account, department))
                db.execute('INSERT INTO material_review_grants(account_id,department) VALUES (%s,%s)',
                           (account, department))
                campus_operations.register(db, campus_operations.Source(key=source, name='智绘学工',
                    kind='人工补充', owner='智绘学工', homepage='https://ssap.example.edu/', department=department,
                    cadence='每日'))
                key = campus_tasks.create(db, account, campus_tasks.Directory(
                    root='https://ssap.example.edu/x.htm', source_id=source), 'https://ssap.example.edu')['id']
                job = db.execute("SELECT row_to_json(j) FROM web_collections j WHERE id=%s", (key,)).fetchone()[0]
                page = db.execute("SELECT id,url,depth,attachment_name,parent_url,issued,title FROM web_pages WHERE job=%s",
                                  (key,)).fetchone()
                # Reading queues the page for analysis (campus_tasks.analyse_page); the proxy
                # swallows the commits inside, so everything rolls back with the test's rows.
                campus_tasks.process(NoCommit(db), job, *page)
                self.assertEqual(db.execute("SELECT count(*) FROM web_analysis_queue WHERE page=%s",
                                            (page[0],)).fetchone()[0], 1, "the read page waits for analysis")
                self.assertEqual(reached, [], "reading alone does not start the workflow")
                self.assertRaises(StopIteration, campus_tasks.analyse_page, NoCommit(db), job, *page)
                self.assertEqual(len(reached), 1, "the analysis reached the information workflow")
            finally:
                db.rollback()

    def test_an_oa_notice_reaches_the_information_workflow(self):
        """An OA notice is read as a document and filed under a file name of its own; that name is
        not a volume (2026-12-22: the first OA notice after the volumes change paused task 22)."""
        reached = []

        def workflow(intake):
            reached.append(intake["document"])
            raise StopIteration("the test stops at the workflow call")

        notice = campus_oa.DETAIL + "1180394777861049229" + campus_oa.SUFFIX

        class Read:
            content = "关于对《研究生指导教师岗位管理办法（征求意见稿）》征求意见的通知\n各学院：请于本周内反馈意见。".encode()
            headers = {"content-type": "text/plain"}

        with identity.connect() as db, \
                patch.object(campus_oa, "retrieve", return_value=Read()), \
                patch.object(campus_oa, "attachments", return_value={}), \
                patch.object(campus_intake, "run_workflow", workflow), \
                patch.dict(os.environ, {'DIFY_INGEST_WORKFLOW_KEY': 'test', 'DIFY_CHAT_BASE_URL': 'http://dify.invalid/v1'}):
            try:
                department = uuid4().hex
                source = uuid4().hex
                account = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                db.execute("""INSERT INTO identity_spaces(account_id,role,department,insights)
                            VALUES (%s,'teacher',%s,true)""", (account, department))
                db.execute('INSERT INTO material_review_grants(account_id,department) VALUES (%s,%s)',
                           (account, department))
                campus_operations.register(db, campus_operations.Source(key=source, name='智绘学工',
                    kind='人工补充', owner='智绘学工', homepage='https://oa.cufe.edu.cn/', department=department,
                    cadence='每日'))
                key = campus_tasks.create(db, account, campus_tasks.Directory(
                    root=campus_oa.INDEX, source_id=source, depth=0), 'https://oa.cufe.edu.cn')['id']
                job = db.execute("SELECT row_to_json(j) FROM web_collections j WHERE id=%s", (key,)).fetchone()[0]
                page_id = db.execute("INSERT INTO web_pages(job,url,depth,title) VALUES (%s,%s,1,%s) RETURNING id",
                                     (key, notice, '征求意见的通知')).fetchone()[0]
                page = db.execute("SELECT id,url,depth,attachment_name,parent_url,issued,title FROM web_pages WHERE id=%s",
                                  (page_id,)).fetchone()
                campus_tasks.process(NoCommit(db), job, *page)
                self.assertEqual(db.execute("SELECT count(*) FROM web_analysis_queue WHERE page=%s",
                                            (page[0],)).fetchone()[0], 1, "the OA notice waits for analysis")
                self.assertRaises(StopIteration, campus_tasks.analyse_page, NoCommit(db), job, *page)
                self.assertEqual(len(reached), 1, "the OA notice reached the information workflow")
            finally:
                db.rollback()

    def test_cancel_removes_the_task_and_keeps_its_tickets(self):
        with identity.connect() as db:
            try:
                department = source = uuid4().hex
                account = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                db.execute('INSERT INTO material_review_grants(account_id,department) VALUES (%s,%s)',
                           (account, department))
                origin = 'https://ssap.cyberpioneer.club'
                campus_operations.register(db, campus_operations.Source(key=source, name='智绘学工',
                    kind='人工补充', owner='智绘学工', homepage=origin, department=department, cadence='每日'))
                item = campus_tasks.Directory(root=origin+'/staff/', source_id=source)
                job = campus_tasks.create(db, account, item, origin)['id']
                other = campus_tasks.create(db, account, campus_tasks.Directory(root=origin+'/news/', source_id=source),
                                            origin)['id']
                # A page that was filed: its ticket and the remembered digest exist independently of the task.
                ticket = db.execute("""INSERT INTO material_review_tickets(source_id,document,version,material,
                    payload_hash,run_id,summary,quality_flags,version_note,is_synthetic)
                    VALUES (%s,'web-test','v1','{}','digest','run','','{}','',false) RETURNING id""", (source,)).fetchone()[0]
                db.execute("UPDATE web_pages SET stage='新增',checked=now(),ticket=%s WHERE job=%s", (ticket, job))
                db.execute('INSERT INTO web_revisions(document,digest,ticket) VALUES (%s,%s,%s)',
                           ('web-test', 'digest', ticket))
                # A finished run is archived by restart; cancel takes the archive away with the task.
                db.execute("UPDATE web_collections SET state='done' WHERE id=%s", (job,))
                campus_tasks.control(db, account, job, 'restart')
                self.assertEqual(db.execute('SELECT count(*) FROM web_collection_history WHERE job=%s',
                                    (job,)).fetchone()[0], 1)
                outsider = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                db.execute('INSERT INTO material_review_grants(account_id,department) VALUES (%s,%s)',
                           (outsider, uuid4().hex))
                with self.assertRaises(HTTPException) as foreign:
                    campus_tasks.control(db, outsider, job, 'cancel')
                self.assertEqual(foreign.exception.status_code, 404)
                self.assertEqual(campus_tasks.control(db, account, job, 'cancel'), {'id': job})
                for table, column in [('web_collections', 'id'), ('web_pages', 'job'),
                                      ('web_collection_history', 'job')]:
                    self.assertEqual(db.execute(f'SELECT count(*) FROM {table} WHERE {column}=%s',
                                        (job,)).fetchone()[0], 0, table)
                self.assertEqual(db.execute('SELECT count(*) FROM material_review_tickets WHERE id=%s',
                                    (ticket,)).fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT count(*) FROM web_revisions WHERE document=%s',
                                    ('web-test',)).fetchone()[0], 1)
                # The account's other task is untouched, and the directory can be registered again.
                profile = campus_store.profile(db, dict(account_id=account, role='teacher'))
                self.assertEqual([row['id'] for row in campus_tasks.queue(db, profile)['items']], [other])
                self.assertNotEqual(campus_tasks.create(db, account, item, origin)['id'], job)
                with self.assertRaises(HTTPException) as gone:
                    campus_tasks.control(db, account, job, 'cancel')
                self.assertEqual(gone.exception.status_code, 404)
            finally:
                db.rollback()

    def test_blank_source_registers_the_site(self):
        with identity.connect() as db:
            try:
                origin = 'https://ssap.cyberpioneer.club'
                account = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                item = campus_tasks.Directory(root=origin+'/news/')
                with self.assertRaises(HTTPException) as ungranted:
                    campus_tasks.create(db, account, item, origin)
                self.assertEqual(ungranted.exception.status_code, 403)
                department = uuid4().hex
                db.execute('INSERT INTO material_review_grants(account_id,department) VALUES (%s,%s)',
                           (account, department))
                campus_tasks.create(db, account, item, origin)
                self.assertEqual(db.execute("""SELECT name,owner,homepage,department,kind FROM campus_sources
                    WHERE key='web-ssap-cyberpioneer-club'""").fetchone(),
                    ('ssap.cyberpioneer.club', 'ssap.cyberpioneer.club', origin+'/', department, '官方数据'))
                # A second directory on the same site is filed under the source registered just now.
                campus_tasks.create(db, account, campus_tasks.Directory(root=origin+'/notices/'), origin)
                self.assertEqual(db.execute('SELECT count(*) FROM campus_sources WHERE key=%s',
                                    ('web-ssap-cyberpioneer-club',)).fetchone()[0], 1)
                outsider = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                db.execute('INSERT INTO material_review_grants(account_id,department) VALUES (%s,%s)',
                           (outsider, uuid4().hex))
                with self.assertRaises(HTTPException) as foreign:
                    campus_tasks.create(db, outsider, campus_tasks.Directory(root=origin+'/'), origin)
                self.assertEqual(foreign.exception.status_code, 403)
            finally:
                db.rollback()
