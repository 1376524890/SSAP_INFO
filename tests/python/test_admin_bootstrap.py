"""The admin bootstrap creates one account and never blocks a start on an existing one."""
import os
import unittest
from uuid import uuid4

import campus_admin
import identity
from identity import connect


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行管理员初始化测试")
class AdminBootstrap(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.login = "bootstrap-" + uuid4().hex[:10]
        self.created = []

    def tearDown(self):
        self.db.rollback()
        for login in self.created:
            row = self.db.execute("SELECT id FROM accounts WHERE login=%s", (login,)).fetchone()
            if row:
                self.db.execute("DELETE FROM material_review_grants WHERE account_id=%s", (row[0],))
                self.db.execute("DELETE FROM campus_access WHERE account_id=%s", (row[0],))
                self.db.execute("DELETE FROM accounts WHERE id=%s", (row[0],))
        self.db.commit()
        self.db.close()

    def bootstrap(self, password, login="admin"):
        # Point the bootstrap at a throwaway login by patching the one literal it looks up.
        import re
        source = open(campus_admin.__file__, encoding="utf-8").read()
        source = source.replace("WHERE login='admin'", f"WHERE login='{login}'").replace(
            "VALUES('admin','admin'", f"VALUES('{login}','admin'")
        scope = {"__file__": campus_admin.__file__, "__name__": "campus_admin_bootstrap_test"}
        exec(compile(source, campus_admin.__file__, "exec"), scope)
        with unittest.mock.patch.dict(os.environ, {"SSAP_ADMIN_PASSWORD": password}):
            scope["initialize"](self.db)
        self.created.append(login)

    def test_short_password_is_refused_only_when_creating(self):
        with self.assertRaises(ValueError):
            self.bootstrap("too-short", login=self.login)
        self.assertIsNone(self.db.execute("SELECT 1 FROM accounts WHERE login=%s", (self.login,)).fetchone())
        self.bootstrap("a-random-initial-password-" + uuid4().hex, login=self.login)
        row = self.db.execute("SELECT role, must_change FROM accounts WHERE login=%s", (self.login,)).fetchone()
        self.assertEqual(row, ("admin", True))
        # Once the account exists, the start must not depend on the password in the environment.
        self.bootstrap("too-short", login=self.login)
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts WHERE login=%s", (self.login,)).fetchone()[0], 1)

    def test_renamed_account_does_not_block_the_start(self):
        long_password = "a-random-initial-password-" + uuid4().hex
        self.bootstrap(long_password, login=self.login)
        self.db.execute("UPDATE accounts SET login=%s WHERE login=%s", (self.login + "-renamed", self.login))
        self.created.append(self.login + "-renamed")
        # No account carries the bootstrap login any more: nothing to create, nothing to enforce.
        self.bootstrap("short", login=self.login)
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts WHERE login=%s OR login=%s",
                                         (self.login, self.login + "-renamed")).fetchone()[0], 1)


import unittest.mock  # noqa: E402
