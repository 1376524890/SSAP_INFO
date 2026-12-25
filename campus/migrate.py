"""Owner-only deployment entry point. No migration DSN in the web container."""
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

import campus.admin as campus_admin
import campus.audit as campus_audit
import campus.context as campus_context
import campus.security as campus_security
import campus.store as campus_store
import identity

ROOT = Path(__file__).resolve().parents[1]


def migrate():
    runtime = os.environ["DATABASE_URL"]
    config = conninfo_to_dict(runtime)
    secret = bytes.fromhex(os.environ["SSAP_DB_SIGNING_KEY"])
    if len(secret) != 32 or config.get("user") != "ssap_app" or len(config.get("password", "")) < 24:
        raise RuntimeError("请配置独立的应用密码和事务签名密钥")
    with psycopg.connect(os.environ["SSAP_MIGRATION_URL"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(27120051)")
        db.execute("SET LOCAL search_path=public,pg_temp")
        if db.info.server_version < 150000 or not db.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname=current_user"
        ).fetchone()[0]:
            raise RuntimeError("需要 PostgreSQL 15+ 隔离的初始化管理员连接")
        if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='ssap_app'").fetchone():
            db.execute(sql.SQL("CREATE ROLE ssap_app LOGIN NOSUPERUSER NOBYPASSRLS NOINHERIT PASSWORD {}")
                       .format(sql.Literal(config["password"])))
        else:
            with psycopg.connect(runtime) as app:
                if app.info.user != "ssap_app" or app.info.dbname != db.info.dbname:
                    raise RuntimeError("应用连接不匹配")
        if not db.execute("""SELECT 1 FROM pg_roles r WHERE rolname='ssap_app' AND rolcanlogin
                AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication)
                AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
                AND NOT EXISTS (SELECT FROM pg_database WHERE datdba=r.oid AND datname=current_database())
                AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid AND relnamespace='public'::regnamespace)
                AND NOT EXISTS (SELECT FROM pg_proc WHERE proowner=r.oid AND pronamespace='public'::regnamespace)
                """).fetchone():
            raise RuntimeError("ssap_app 存在额外权限或拥有数据库对象，拒绝迁移")
        identity.initialize(db)
        campus_store.initialize(db)
        campus_context.initialize(db)
        campus_audit.initialize(db)
        campus_admin.initialize(db)
        db.execute((ROOT / "migrations/001_profiles.sql").read_text())
        db.execute((ROOT / "migrations/002_portrait_state.sql").read_text())
        db.execute((ROOT / "migrations/003_portrait_activities.sql").read_text())
        db.execute((ROOT / "migrations/004_record_edit.sql").read_text())
        pads = [bytes(b ^ pad for b in secret.ljust(64, b"\0")) for pad in (0x36, 0x5c)]
        db.execute("INSERT INTO ssap_keys VALUES(true,%s,%s) ON CONFLICT DO NOTHING", pads)
        if not db.execute("SELECT 1 FROM ssap_keys WHERE ipad=%s AND opad=%s", pads).fetchone():
            raise RuntimeError("签名密钥与现有数据库不一致，拒绝覆盖")
        db.execute("DELETE FROM request_contexts WHERE expires_at<now()-interval '1 day'")
        db.execute("DELETE FROM sessions WHERE expires<=now()")
    with psycopg.connect(runtime) as app:
        campus_security.verify_runtime(app)


if __name__ == "__main__":
    migrate()
