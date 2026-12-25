"""Local credentials, platform identities and revocable browser sessions."""
import argparse
import getpass
import hashlib
import hmac
import os
import secrets

import psycopg
import campus.security as security
from fastapi import Depends, HTTPException, Request, Response

HOME = {"student": "/", "teacher": "/staff/", "admin": "/admin/"}
COOKIE = "ssap_session"
HOURS = 8

def connect():
    return psycopg.connect(os.environ["DATABASE_URL"])

def password_hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1,
                          maxmem=64 * 1024**2, dklen=32)

def credential(password):
    salt = secrets.token_bytes(16)
    return salt, password_hash(password, salt)

def password_problem(password):
    """Why a user cannot set ``password``, or ``None``. The rule (2026-12-21): 8 to 256 characters with a
    letter, a digit and a special character in it, and nothing more (no case rule, no word list)."""
    if not 8 <= len(password) <= 256:
        return "新密码需要 8 至 256 个字符"
    missing = [name for name, found in (
        ("字母", any(c.isalpha() for c in password)),
        ("数字", any(c.isdigit() for c in password)),
        ("特殊字符", any(not c.isalnum() and not c.isspace() for c in password)),
    ) if not found]
    return "新密码需要同时包含字母、数字和特殊字符，缺少" + "、".join(missing) if missing else None

def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS accounts (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        login text NOT NULL UNIQUE, role text NOT NULL CHECK(role IN ('student','teacher')),
        active boolean NOT NULL DEFAULT true, salt bytea NOT NULL, digest bytea NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS sessions (
        digest bytea PRIMARY KEY, account_id bigint NOT NULL REFERENCES accounts(id),
        expires timestamptz NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS identity_links (
        issuer text NOT NULL, subject text NOT NULL, account_id bigint NOT NULL REFERENCES accounts(id),
        PRIMARY KEY(issuer,subject))""")
    db.execute("ALTER TABLE sessions ADD COLUMN IF NOT EXISTS active_role text")
    db.execute("""CREATE TABLE IF NOT EXISTS identity_spaces (
        account_id bigint NOT NULL REFERENCES accounts(id), role text NOT NULL CHECK(role IN ('student','teacher')),
        department text NOT NULL DEFAULT '', position text NOT NULL DEFAULT '', insights boolean NOT NULL DEFAULT false,
        PRIMARY KEY(account_id, role), CHECK(role='teacher' OR (position='' AND NOT insights)))""")
    db.execute("""ALTER TABLE accounts ADD COLUMN IF NOT EXISTS must_change boolean NOT NULL DEFAULT false;
        ALTER TABLE accounts ADD COLUMN IF NOT EXISTS name text NOT NULL DEFAULT '';
        ALTER TABLE accounts ADD COLUMN IF NOT EXISTS info jsonb NOT NULL DEFAULT '{}';
        ALTER TABLE accounts ADD COLUMN IF NOT EXISTS created_at timestamptz;
        ALTER TABLE accounts ALTER COLUMN created_at SET DEFAULT now();
        ALTER TABLE accounts DROP CONSTRAINT IF EXISTS accounts_role_check;
        ALTER TABLE accounts ADD CONSTRAINT accounts_role_check CHECK(role IN ('student','teacher','admin'))""")
    if os.getenv("DEMO_ACCOUNTS_ENABLED", "true").lower() != "true":
        return
    for role in ("student", "teacher"):
        login = role + "01"
        if not db.execute("SELECT 1 FROM accounts WHERE login=%s", (login,)).fetchone():
            password = os.environ[role.upper() + "_DEMO_PASSWORD"]
            if len(password) < 12:
                raise ValueError("Initial password must have at least 12 characters")
            db.execute("INSERT INTO accounts(login,role,salt,digest) VALUES(%s,%s,%s,%s) ON CONFLICT(login) DO NOTHING",
                       (login, role, *credential(password)))

def authenticate(db, login, password):
    security._sign(db, "login", login)
    db.execute("SELECT ssap_login_lock()")
    row = db.execute("SELECT id,role,active,salt,digest FROM accounts WHERE login=%s", (login,)).fetchone()
    digest = password_hash(password, bytes(row[3]) if row else bytes(16))
    if not row or not hmac.compare_digest(digest, bytes(row[4])) or not row[2]:
        raise HTTPException(401, "账号或密码错误，或账号已停用")
    return row[0], row[1]

def session_digest(request):
    return hashlib.sha256(request.cookies.get(COOKIE, "").encode()).digest()

def issue_session(db, account_id, request, response, role=None):
    token = secrets.token_urlsafe(32)
    security.bind_session(db, session_digest(request), restricted=True)
    db.execute("DELETE FROM sessions WHERE digest=%s", (session_digest(request),))
    digest = hashlib.sha256(token.encode()).digest()
    security._sign(db, "issue", f"{account_id}:{role}:{digest.hex()}")
    db.execute("INSERT INTO sessions(digest,account_id,expires,active_role) VALUES(%s,%s,now()+%s * interval '1 hour',%s)",
               (hashlib.sha256(token.encode()).digest(), account_id, HOURS, role))
    response.set_cookie(COOKIE, token, max_age=HOURS*3600, httponly=True, samesite="strict",
                        secure=os.getenv("COOKIE_SECURE") == "true")

def session_user(db, request, *, lock=False, restricted=False):
    if COOKIE not in request.cookies:
        return None
    digest = session_digest(request)
    security.bind_session(db, digest, restricted=restricted)
    if lock:
        db.execute("SELECT ssap_lock_session()")
    row = db.execute("""SELECT a.id,a.login,COALESCE(s.active_role,a.role) AS role,a.must_change
                          FROM sessions s JOIN accounts a ON a.id=s.account_id
                         WHERE s.digest=%s AND s.expires>statement_timestamp() AND a.active AND a.id=ssap_session_uid()""",
                     (digest,)).fetchone()
    if row and row[3]:
        if not restricted:
            return None
        return security.Principal({"account_id": row[0], "login": row[1], "role": row[2], "home": "/password", "must_change": True}, digest)
    if row:
        return security.Principal({"account_id": row[0], "login": row[1], "role": row[2], "home": HOME[row[2]]}, digest)
    return None


def current(request: Request):
    if COOKIE not in request.cookies:
        return None
    with connect() as db:
        return session_user(db, request, restricted=request.url.path in ("/password", "/api/password", "/api/me", "/login"))


def roles(db, user):
    return [r[0] for r in db.execute(
        "SELECT role FROM accounts WHERE id=%s UNION SELECT role FROM identity_spaces WHERE account_id=%s ORDER BY role",
        (user["account_id"], user["account_id"])).fetchall()]


def require_role(role):
    def authorize(user=Depends(current)):
        if not user:
            raise HTTPException(401, "请登录")
        if user["role"] != role:
            raise HTTPException(403, "当前身份没有此权限")
        return user
    return authorize

def manage():
    parser = argparse.ArgumentParser(description="平台账号管理")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list")
    for action in ("create", "role", "enable", "disable", "password"):
        command = commands.add_parser(action)
        command.add_argument("login")
        if action in ("create", "role"):
            command.add_argument("role", choices=("student","teacher"))
    for action in ("grant-space", "revoke-space"):
        command = commands.add_parser(action)
        command.add_argument("login")
        command.add_argument("role", choices=("student","teacher"))
        command.add_argument("--operator", default=getpass.getuser())
        if action == "grant-space":
            command.add_argument("department")
            command.add_argument("--position", default="")
            command.add_argument("--insights", action="store_true")
    args = parser.parse_args()
    with connect() as db:
        if args.action == "list":
            for row in db.execute("SELECT login,role,active FROM accounts ORDER BY login"):
                print(*row)
            return
        if args.action == "create":
            salt, digest = credential(args.login)
            db.execute("INSERT INTO accounts(login,role,salt,digest,must_change) VALUES(%s,%s,%s,%s,true)",
                       (args.login, args.role, salt, digest))
            return
        if args.action == "password":
            password = getpass.getpass("新密码（8 至 256 个字符，含字母、数字和特殊字符）：")
            problem = password_problem(password)
            if problem:
                parser.error(problem)
            salt, digest = credential(password)
        row = db.execute("SELECT id,role FROM accounts WHERE login=%s FOR UPDATE", (args.login,)).fetchone()
        if not row:
            parser.error("账号不存在")
        if args.action in ("grant-space", "revoke-space"):
            if args.role == row[1]:
                parser.error("主身份请通过 python -m campus.operations grant 管理")
            if args.action == "grant-space":
                if args.role == "student" and (args.position or args.insights):
                    parser.error("学生身份不能授予教师岗位或研判权限")
                db.execute("""INSERT INTO identity_spaces VALUES(%s,%s,%s,%s,%s)
                              ON CONFLICT(account_id,role) DO UPDATE SET department=excluded.department,
                                 position=excluded.position, insights=excluded.insights""",
                           (row[0], args.role, args.department, args.position, args.insights))
            else:
                db.execute("DELETE FROM identity_spaces WHERE account_id=%s AND role=%s", (row[0], args.role))
            db.execute("INSERT INTO campus_audit(action,target,operator) VALUES(%s,%s,%s)",
                       (args.action, f"{row[0]}:{args.role}", args.operator))
        elif args.action == "role":
            changed = db.execute("UPDATE accounts SET role=%s WHERE id=%s AND role <> %s",
                                 (args.role, row[0], args.role)).rowcount
            if changed:
                db.execute("DELETE FROM identity_spaces WHERE account_id=%s", (row[0],))
                db.execute("UPDATE campus_access SET position='', insights=false WHERE account_id=%s", (row[0],))
        elif args.action == "password":
            db.execute("UPDATE accounts SET salt=%s,digest=%s,must_change=true WHERE id=%s", (salt, digest, row[0]))
        else:
            db.execute("UPDATE accounts SET active=%s WHERE id=%s", (args.action == "enable", row[0]))
        db.execute("DELETE FROM sessions WHERE account_id=%s", (row[0],))

if __name__ == "__main__":
    manage()
