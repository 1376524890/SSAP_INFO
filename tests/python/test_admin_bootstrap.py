"""The admin bootstrap creates one account and never blocks a start on an existing one."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import campus.admin as campus_admin
from identity import connect

LONG = "a-random-initial-password-"


def bootstrap(db, login, password):
    """Run the real ``initialize`` with its bootstrap login pointed at ``login``."""
    with patch.object(campus_admin, "BOOTSTRAP_LOGIN", login), patch.dict(os.environ, {"SSAP_ADMIN_PASSWORD": password}):
        campus_admin.initialize(db)


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行管理员初始化测试")
class AdminBootstrap(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.login = "bootstrap-" + uuid4().hex[:10]
        # The deployment may already have bootstrapped its own admin; that must not make the
        # code under test return early. Demote it inside the transaction (rolled back in tearDown).
        self.db.execute("UPDATE accounts SET role='teacher' WHERE role='admin'")

    def tearDown(self):
        self.db.rollback()
        self.db.close()

    def test_short_password_is_refused_only_when_creating(self):
        with self.assertRaises(ValueError):
            bootstrap(self.db, self.login, "too-short")
        self.assertIsNone(self.db.execute("SELECT 1 FROM accounts WHERE login=%s", (self.login,)).fetchone())
        bootstrap(self.db, self.login, LONG + uuid4().hex)
        row = self.db.execute("SELECT role, must_change FROM accounts WHERE login=%s", (self.login,)).fetchone()
        self.assertEqual(row, ("admin", True))
        # Once an admin exists the start no longer depends on the password in the environment.
        bootstrap(self.db, self.login, "too-short")
        bootstrap(self.db, self.login + "-other", "too-short")
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts WHERE login IN (%s,%s)",
                                         (self.login, self.login + "-other")).fetchone()[0], 1)

    def test_renamed_account_does_not_block_the_start(self):
        bootstrap(self.db, self.login, LONG + uuid4().hex)
        # The console cannot change a login; the operator does it in the database.
        self.db.execute("UPDATE accounts SET login=%s WHERE login=%s", (self.login + "-renamed", self.login))
        bootstrap(self.db, self.login, "short")
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts WHERE login IN (%s,%s)",
                                         (self.login, self.login + "-renamed")).fetchone()[0], 1)
        row = self.db.execute("SELECT login, role FROM accounts WHERE login=%s", (self.login + "-renamed",)).fetchone()
        self.assertEqual(row, (self.login + "-renamed", "admin"))
