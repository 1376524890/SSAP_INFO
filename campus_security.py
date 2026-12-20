"""Transaction-local capabilities. Never serialize the session digest into a user mapping."""
from contextlib import contextmanager
import hmac
import json
import os

from fastapi import HTTPException
import psycopg


class Principal(dict):
    def __init__(self, data, digest):
        super().__init__(data)
        self.digest = digest


def _sign(db, purpose, value):
    if db.autocommit and not db.info.transaction_status:
        raise RuntimeError("身份绑定需要显式事务")
    xid = db.execute("SELECT pg_current_xact_id()::text").fetchone()[0]
    body = json.dumps([xid, purpose, value], ensure_ascii=False, separators=(",", ":"))
    key = bytes.fromhex(os.environ["SSAP_DB_SIGNING_KEY"])
    if len(key) != 32:
        raise RuntimeError("SSAP_DB_SIGNING_KEY 须为 32 字节")
    mac = hmac.digest(key, body.encode(), "sha256").hex()
    db.execute("SELECT set_config('ssap.claim',%s,true),set_config('ssap.mac',%s,true)", (body, mac))


def bind_portrait_worker(db):
    _sign(db, "portrait-worker", "refresh")


def bind_session(db, digest, *, restricted=False):
    _sign(db, "restricted" if restricted else "session", digest.hex())


def bind_callback(db, handle_hash):
    _sign(db, "callback", handle_hash)


def current_principal(db):
    return db.execute("SELECT ssap_principal()").fetchone()[0]


def bind_principal(db, principal):
    if not isinstance(principal, Principal):
        raise HTTPException(401, "请重新登录")
    previous = current_principal(db)
    if previous and any(previous[k] != principal[k] for k in ("account_id", "role", "login")):
        raise HTTPException(403, "同一事务不能切换账号")
    bind_session(db, principal.digest)
    scope = current_principal(db)
    if not scope or any(scope[k] != principal[k] for k in ("account_id", "role", "login")):
        raise HTTPException(401, "会话已变化，请重新登录")
    return scope


@contextmanager
def connect_as(user):
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        bind_principal(db, user)
        yield db


def verify_runtime(db):
    if db.info.server_version < 150000:
        raise RuntimeError("需要 PostgreSQL 15 或更高版本")
    ok = db.execute("""SELECT current_user='ssap_app' AND session_user=current_user
        AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
        AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
        AND NOT has_database_privilege(current_database(),'CREATE')
        AND NOT has_schema_privilege('public','CREATE')
        AND NOT has_any_column_privilege('ssap_keys','SELECT')
        AND NOT has_any_column_privilege('campus_current_sheets','SELECT')
        AND NOT has_function_privilege('ssap_scope(bigint,text)','EXECUTE')
        AND NOT EXISTS (SELECT FROM pg_inherits WHERE inhparent='campus_student_records'::regclass
                        AND has_any_column_privilege(inhrelid,'SELECT,INSERT,UPDATE'))
        FROM pg_roles r WHERE rolname=current_user""").fetchone()
    if not ok or not ok[0]:
        raise RuntimeError("应用必须使用无特权的独立 ssap_app 账号")
    names = ["material_originals", "campus_attachments", "campus_data_versions", "campus_workbooks", "campus_workbook_sheets", "material_review_grants",
             "accounts", "sessions", "identity_spaces", "campus_access", "request_contexts",
             "campus_roster_profiles", "campus_profile_batches", "campus_profile_changes", "campus_profile_grants",
             "campus_student_records", *["campus_student_" + k for k in
                                         ("grades", "credits", "courses", "awards", "discipline", "competitions", "research",
                                          "work", "practice", "hardship", "funding", "disbursement")],
             "campus_record_imports", "campus_record_rows", "campus_record_evidence", "campus_record_changes", "campus_contacts",
             "campus_record_headers"]
    count = db.execute("""SELECT count(*) FROM pg_class c WHERE relnamespace='public'::regnamespace
        AND relname=ANY(%s) AND relrowsecurity AND relforcerowsecurity AND row_security_active(oid)
        AND NOT pg_has_role(relowner,'MEMBER') AND NOT has_table_privilege(oid,'TRUNCATE')
        AND (c.relispartition OR EXISTS (SELECT FROM pg_policy
             WHERE polrelid=c.oid AND polname='ssap_write' AND polwithcheck IS NOT NULL)
             OR (c.relname='sessions' AND EXISTS (SELECT FROM pg_policy
             WHERE polrelid=c.oid AND polname='ssap_insert' AND polwithcheck IS NOT NULL)))
        AND NOT EXISTS (SELECT FROM pg_policy WHERE polrelid=c.oid AND polname NOT IN
        ('ssap_read','ssap_write','ssap_insert','ssap_remove'))""", (names,)).fetchone()[0]
    if count != len(names) or not db.execute("""SELECT 'security_invoker=true'=ANY(reloptions)
            FROM pg_class WHERE oid='campus_profiles'::regclass""").fetchone()[0]:
        raise RuntimeError("档案 RLS、分区或视图检查失败")
    _sign(db, "probe", "ready")
    if db.execute("SELECT ssap_claim('probe')").fetchone()[0] != "ready" or current_principal(db):
        raise RuntimeError("事务签名校验失败")
    if db.execute("""SELECT 1 FROM campus_student_records UNION ALL
                SELECT 1 FROM campus_roster_profiles LIMIT 1""").fetchone():
        raise RuntimeError("未绑定身份时档案可见")
