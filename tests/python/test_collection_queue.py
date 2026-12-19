"""Directory boundary checks and transactional PostgreSQL queue integration."""
import os
import unittest
from uuid import uuid4

from fastapi import HTTPException

import campus_crawler as crawler
import campus_operations
import campus_store
import campus_tasks
import identity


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
                campus_operations.register(db, campus_operations.Source(key=source, name='智慧学工',
                    kind='人工补充', owner='智慧学工', homepage=origin, department=department, cadence='每日'))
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
                campus_operations.register(db, campus_operations.Source(key=source, name='智慧学工',
                    kind='人工补充', owner='智慧学工', homepage=origin, department=department, cadence='每日'))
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
