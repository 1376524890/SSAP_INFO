import unittest

import campus.crawler as crawler
import campus.oa as auth


class CollectionAuthTests(unittest.TestCase):
    def test_notice_and_query_survive(self):
        self.assertEqual(crawler.directory(auth.INDEX), auth.INDEX)
        key = "-6224377827511548319"
        detail = auth.DETAIL + key + auth.SUFFIX
        self.assertEqual(auth.notice_id(crawler.directory(detail)), key)
        self.assertFalse(auth.supported(detail + "&extra=1"))

    def test_path_boundaries(self):
        base = crawler.directory("https://ie.cufe.edu.cn/news")
        self.assertEqual(base, "https://ie.cufe.edu.cn/news")
        self.assertTrue(crawler.in_scope(base + "/article.html", base))
        self.assertFalse(crawler.in_scope(base + "letter", base))
        self.assertFalse(crawler.in_scope(auth.INDEX, base))
        self.assertTrue(crawler.in_scope(auth.INDEX + "&page=2", auth.INDEX))

    def test_scope_and_job_isolation(self):
        self.assertTrue(auth.school(auth.INDEX))
        for url in ("http://oa.cufe.edu.cn/", "https://oa.cufe.edu.cn.example.org/",
                    "https://authserver.cufe.edu.cn/authserver/login", "https://user@oa.cufe.edu.cn/"):
            self.assertFalse(auth.school(url))
        self.assertNotEqual(auth.job_key(1, 2), auth.job_key(1, 3))
        self.assertNotEqual(auth.job_key(1, 2), auth.job_key(2, 2))
        # One school session per account, reused by all of the account's collection tasks.
        self.assertEqual(auth.session_handle(1), auth.session_handle(1))
        self.assertNotEqual(auth.session_handle(1), auth.session_handle(2))
        self.assertNotEqual(auth.session_handle(1), auth.job_key(1, 2))
        with self.assertRaises(ValueError):
            crawler.directory(auth.INDEX + "&password=")
