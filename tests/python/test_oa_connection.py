"""OA collection reuses one account session and fetches a notice with its attachments in one pass.

These checks pin three things that caused the frequent 「掉线」 and repeated-login loop:
- the reader handle is per school account, not per collection task;
- attachments come from the reader's cached notice data, never from copied cookies;
- downloads run inside the reader's browser session and report a lost login distinctly from a bad file.
"""
import importlib.util
import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, urlencode
from uuid import uuid4

import campus.oa as campus_oa
import identity


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=b"", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.content = content
        self.headers = headers or {}

    @property
    def is_success(self):
        return 200 <= self.status_code < 300

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeClient:
    response = FakeResponse()
    calls = []

    def __init__(self, *args, **kwargs):
        self.cookies = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, json=None, **kwargs):
        FakeClient.calls.append(json)
        return FakeClient.response


def notice_url(key="123456"):
    return campus_oa.DETAIL + key + campus_oa.SUFFIX


class AccountSessionHandle(unittest.TestCase):
    def test_one_handle_per_account_shared_by_all_its_tasks(self):
        self.assertEqual(campus_oa.session_handle(7), campus_oa.session_handle(7))
        self.assertNotEqual(campus_oa.session_handle(7), campus_oa.session_handle(8))
        self.assertNotEqual(campus_oa.session_handle(7), campus_oa.job_key(7, 22))

    def test_retrieve_and_access_address_the_account_session(self):
        FakeClient.calls = []
        FakeClient.response = FakeResponse(200, {"items": []})
        job = {"account_id": 7, "id": 22, "root": campus_oa.INDEX, "page_limit": 5000}
        with patch.object(campus_oa.httpx, "Client", FakeClient):
            campus_oa.retrieve(job, campus_oa.INDEX)
            campus_oa.access(job, notice_url())
        self.assertEqual([call["handle"] for call in FakeClient.calls],
                         [campus_oa.session_handle(7)] * 2)
        self.assertEqual([call["action"] for call in FakeClient.calls], ["index", "cookies"])

    def test_a_lost_reader_session_is_login_required(self):
        FakeClient.response = FakeResponse(409)
        job = {"account_id": 7, "id": 22, "root": campus_oa.INDEX, "page_limit": 20}
        with patch.object(campus_oa.httpx, "Client", FakeClient), \
                self.assertRaises(campus_oa.LoginRequired):
            campus_oa.retrieve(job, notice_url())


class AttachmentsComeFromTheReader(unittest.TestCase):
    def test_the_list_is_asked_from_the_reader_not_loaded_with_copied_cookies(self):
        key = "123456"
        FakeClient.calls = []
        FakeClient.response = FakeResponse(200, {"attachments": [
            {"id": "f1", "url": "https://oa.cufe.edu.cn/seeyon/fileDownload.do?fileId=f1&filename=a.pdf", "name": "a.pdf"},
            {"id": "f2", "url": "https://oa.cufe.edu.cn/seeyon/fileDownload.do?fileId=f2&filename=b.zip", "name": "b.zip"},
        ]})
        job = {"account_id": 7, "id": 22, "root": campus_oa.INDEX, "page_limit": 20}
        with patch.object(campus_oa.httpx, "Client", FakeClient):
            files = campus_oa.attachments(job, notice_url(key))
        self.assertEqual(FakeClient.calls, [{"handle": campus_oa.session_handle(7),
                                             "action": "attachments", "notice": key}])
        self.assertEqual(files, {
            "https://oa.cufe.edu.cn/seeyon/fileDownload.do?fileId=f1&filename=a.pdf": "a.pdf",
            "https://oa.cufe.edu.cn/seeyon/fileDownload.do?fileId=f2&filename=b.zip": "b.zip",
        })

    def test_the_download_runs_in_the_reader_browser_session(self):
        FakeClient.calls = []
        FakeClient.response = FakeResponse(200, content=b"%PDF-1.7\n%test")
        name = "通知.pdf"
        url = "https://oa.cufe.edu.cn/seeyon/fileDownload.do?" + urlencode(
            {"method": "download", "fileId": "f1", "filename": name}, quote_via=quote)
        job = {"account_id": 7, "id": 22, "root": campus_oa.INDEX, "page_limit": 20}
        with patch.object(campus_oa.httpx, "Client", FakeClient):
            content = campus_oa.attachment(job, url, notice_url())
        self.assertEqual(content, b"%PDF-1.7\n%test")
        self.assertEqual(FakeClient.calls, [{"handle": campus_oa.session_handle(7),
                                             "action": "download", "url": url, "referer": notice_url()}])

    def test_lost_login_and_broken_download_stay_distinct(self):
        job = {"account_id": 7, "id": 22, "root": campus_oa.INDEX, "page_limit": 20}
        url = "https://oa.cufe.edu.cn/seeyon/fileDownload.do?" + urlencode(
            {"method": "download", "fileId": "f1", "filename": "通知.pdf"}, quote_via=quote)
        for status, expected in ((409, campus_oa.LoginRequired), (422, campus_oa.DownloadBroken)):
            FakeClient.response = FakeResponse(status, {"detail": "会话或文件异常"})
            with patch.object(campus_oa.httpx, "Client", FakeClient), self.assertRaises(expected):
                campus_oa.attachment(job, url, notice_url())

    def test_a_page_under_a_file_name_is_not_filed_as_the_file(self):
        FakeClient.response = FakeResponse(200, content=b"<!doctype html><html>not a file</html>")
        url = "https://oa.cufe.edu.cn/seeyon/fileDownload.do?" + urlencode(
            {"method": "download", "fileId": "f1", "filename": "通知.pdf"}, quote_via=quote)
        job = {"account_id": 7, "id": 22, "root": campus_oa.INDEX, "page_limit": 20}
        with patch.object(campus_oa.httpx, "Client", FakeClient), \
                self.assertRaises(campus_oa.DownloadBroken):
            campus_oa.attachment(job, url, notice_url())

    def test_the_platform_parser_lists_every_non_image_attachment(self):
        data = [
            {"filename": "通知.pdf", "fileUrl": "f1", "extension": "pdf", "mimeType": "application/pdf", "v": "v1"},
            {"filename": "附件.zip", "fileUrl": "f2", "extension": "zip", "mimeType": "application/zip"},
            {"filename": "海报.jpg", "fileUrl": "f3", "extension": "jpg", "mimeType": "image/jpeg"},
        ]
        text = '<div attsdata=\'' + json.dumps(data, ensure_ascii=False) + '\'></div>'
        links = campus_oa._attachment_links(text)
        self.assertEqual([(item_id, name) for item_id, _, name in links],
                         [("f1", "通知.pdf"), ("f2", "附件.zip")])
        self.assertIn("fileDownload.do", links[0][1])
        self.assertIn("fileUpload.do", links[1][1])


def load_reader():
    """Import oa/reader.py without Playwright installed (unit tests only exercise pure helpers)."""
    path = Path(__file__).resolve().parents[2] / "oa" / "reader.py"
    if not path.is_file():
        raise unittest.SkipTest("oa/reader.py is not in this test environment")
    if "playwright.async_api" not in sys.modules:
        playwright = types.ModuleType("playwright")
        api = types.ModuleType("playwright.async_api")

        class Error(Exception):
            pass

        class Dummy:
            pass

        api.BrowserContext = Dummy
        api.Page = Dummy
        api.Response = Dummy
        api.Error = Error

        async def async_playwright():
            raise RuntimeError("not used in helper tests")

        api.async_playwright = async_playwright
        playwright.async_api = api
        sys.modules["playwright"] = playwright
        sys.modules["playwright.async_api"] = api
    spec = importlib.util.spec_from_file_location("oa_reader_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReaderHelpers(unittest.TestCase):
    def setUp(self):
        self.reader = load_reader()

    def test_lost_page_detection(self):
        self.assertTrue(self.reader.lost_answer("<html>已被迫下线，请重新登录</html>".encode(), "text/html"))
        self.assertFalse(self.reader.lost_answer(b"%PDF-1.7", "application/pdf"))
        self.assertTrue(self.reader.login_address("https://authserver.cufe.edu.cn/authserver/login?service=x"))

    def test_notice_key_only_accepts_bulletin_view_addresses(self):
        self.assertEqual(self.reader.notice_key(notice_url("-93531342879176270")), "-93531342879176270")
        self.assertEqual(self.reader.notice_key(self.reader.OA + "/seeyon/bulData.do?method=bulIndex"), "")
        self.assertEqual(self.reader.notice_key("https://oa.cufe.edu.cn.example.org/seeyon/bulData.do?method=bulView&bulId=1"), "")

    def test_reader_collects_all_non_image_attachments(self):
        data = [
            {"filename": "通知.docx", "fileUrl": "f1", "extension": "docx",
             "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "v": "9"},
            {"filename": "附件.rar", "fileUrl": "f2", "extension": "rar", "mimeType": "application/x-rar"},
            {"filename": "图片.png", "fileUrl": "f3", "extension": "png", "mimeType": "image/png"},
        ]
        html = '<span attsdata=\'' + json.dumps(data, ensure_ascii=False) + '\'></span>'
        links = self.reader.attsdata_links(html)
        self.assertEqual([(item_id, name) for item_id, _, name in links],
                         [("f1", "通知.docx"), ("f2", "附件.rar")])
        self.assertIn("fileDownload.do", links[0][1])
        self.assertIn("fileUpload.do", links[1][1])


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class LoginMonitorSQL(unittest.TestCase):
    """One auto-login per account, paced retries, and one login resuming every waiting task."""

    def test_one_login_per_account_and_backoff_between_retries(self):
        account = source = None
        with identity.connect() as db:
            try:
                source = uuid4().hex
                account = db.execute("""INSERT INTO accounts(login,role,salt,digest)
                    VALUES (%s,'teacher',%s,%s) RETURNING id""",
                    (uuid4().hex, *identity.credential(uuid4().hex))).fetchone()[0]
                campus = "oa" + uuid4().hex[:10]
                db.execute("""INSERT INTO campus_sources(key,name,kind,owner,homepage,department,cadence)
                    VALUES (%s,'OA 测试','官方数据','测试','https://oa.cufe.edu.cn/','','每日')""", (source,))
                db.execute("""INSERT INTO campus_logins(account_id,campus_account,password,enabled,status)
                    VALUES (%s,%s,%s,true,'offline')""", (account, campus, b"sealed"))
                ids = [db.execute("""INSERT INTO web_collections(account_id,source_id,root,origin,depth,
                        page_limit,daily,state,message,login_at)
                    VALUES (%s,%s,%s,'https://oa.cufe.edu.cn',0,20,false,'paused',%s,NULL) RETURNING id""",
                    (account, source, campus_oa.INDEX, campus_oa.WAIT)).fetchone()[0] for _ in range(2)]
                due = [row for row in campus_oa._due_login_jobs(db) if row[1] == account]
                self.assertEqual(len(due), 1, "two waiting tasks of one account trigger one login, not two")
                self.assertEqual(due[0][4], campus)
                # After one attempt the next one waits 5 minutes (not 5 seconds), then 15 minutes.
                db.execute("""UPDATE web_collections SET login_retries=1, login_attempt_at=now()
                    WHERE account_id=%s""", (account,))
                self.assertEqual([row for row in campus_oa._due_login_jobs(db) if row[1] == account], [])
                db.execute("""UPDATE web_collections SET login_attempt_at=now() - interval '6 minutes'
                    WHERE account_id=%s""", (account,))
                self.assertEqual(len([row for row in campus_oa._due_login_jobs(db) if row[1] == account]), 1)
                db.execute("""UPDATE web_collections SET login_retries=2, login_attempt_at=now() - interval '6 minutes'
                    WHERE account_id=%s""", (account,))
                self.assertEqual([row for row in campus_oa._due_login_jobs(db) if row[1] == account], [])
                # One successful login (or one live session) sends every waiting task back to work.
                resumed = campus_oa._resume_waiting_jobs(db, account)
                self.assertEqual(sorted(row[0] for row in resumed), sorted(ids))
                states = db.execute("""SELECT state, message, login_retries FROM web_collections
                    WHERE account_id=%s""", (account,)).fetchall()
                self.assertEqual(states, [("queued", "", 0), ("queued", "", 0)])
            finally:
                db.rollback()
                if account is not None:
                    db.execute("DELETE FROM web_collections WHERE account_id=%s", (account,))
                    db.execute("DELETE FROM campus_logins WHERE account_id=%s", (account,))
                if source is not None:
                    db.execute("DELETE FROM campus_sources WHERE key=%s", (source,))
                if account is not None:
                    db.execute("DELETE FROM accounts WHERE id=%s", (account,))
                db.commit()


if __name__ == "__main__":
    unittest.main()

