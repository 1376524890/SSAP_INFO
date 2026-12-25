"""The worker and the request handler use the same single-process job namespace."""
from contextlib import suppress
from hashlib import sha256
from secrets import token_bytes
from typing import Literal
from uuid import UUID
import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, quote, unquote, urlencode, urlsplit

from cryptography.fernet import Fernet
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from psycopg import OperationalError
from pydantic import BaseModel, Field, ValidationError

import campus.security as security
import identity

logger = logging.getLogger(__name__)


def _handle_salt():
    """Stable handle salt derived from the deployment signing key.

    A random salt per process (before 2026-12-20) meant every app restart/deploy changed every
    reader handle: the reader kept the logged-in browser context, but the app's next request used a
    new key and got 「本次认证已结束」, so the collection paused and the login looked lost."""
    key = os.getenv("SSAP_DB_SIGNING_KEY", "")
    try:
        raw = bytes.fromhex(key)
        if len(raw) == 32:
            return hmac.new(raw, b"ssap-oa-handle", hashlib.sha256).digest()
    except ValueError:
        pass
    return token_bytes(32)


_SALT = _handle_salt()
INDEX = "https://oa.cufe.edu.cn/seeyon/bulData.do?method=bulIndex"
DETAIL = INDEX.replace("bulIndex", "bulView&bulId=")
SUFFIX = "&from=list&spaceType=&spaceId="
WAIT = "等待学校统一身份认证"
SERVICE = "http://oa-reader:8091/action"
RETRY_LIMIT = 3
# The project login rule (2026-12-20): one school account at a time, at most three login attempts
# per school account in any 15-minute window, for automatic and manual logins alike.
LOGIN_LIMIT = 3
LOGIN_WINDOW_MINUTES = 15
CHECK_INTERVAL = 30
_LAST_PROBE = 0.0


class LoginRequired(Exception):
    pass


class DownloadBroken(ValueError):
    """The school answered a file's address with a page or with nothing. The session or the school's
    download service is at fault, not the file: the page is read again after a new authentication
    (2026-12-20: from 13:50 every attachment of task 21 came back as a non-file — 131 Office files
    「已损坏」, 55 PDF, 38 .doc, 11 .xls — and was filed as a broken file)."""


BINARY = {".pdf", ".doc", ".dot", ".docx", ".dotx", ".xls", ".xlsx", ".xlsm", ".pptx", ".wps", ".zip", ".rar", ".7z", ".mp4"}
SIGNATURES = (b"%PDF-", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", b"PK\x03\x04", b"Rar!\x1a\x07", b"7z\xbc\xaf\x27\x1c",
              b"{\\rtf")


def file_like(name, content):
    """Whether the bytes are the kind of file the name promises.

    A binary extension needs a binary signature; anything else only needs to be there at all. A
    page or an empty body under a file's name is the school's answer, not the file."""
    if not content:
        return False
    suffix = Path(unquote(name)).suffix.lower()
    if suffix in BINARY:
        return any(content.startswith(mark) for mark in SIGNATURES)
    return True


def notice_id(url):
    match = re.fullmatch(re.escape(DETAIL) + r"(-?[0-9]{1,20})(?:" + re.escape(SUFFIX) + ")?", url)
    return match[1] if match else ""


def supported(url):
    return url == INDEX or bool(notice_id(url))


def school(url):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname != "authserver.cufe.edu.cn"
            and bool(re.fullmatch(r"[a-z0-9.-]+\.cufe\.edu\.cn", parts.netloc)))


def job_key(account, job):
    return sha256(_SALT + f"job:{account}:{job}".encode()).hexdigest()


def session_handle(account):
    """The reader handle of one school account, shared by every collection task it owns.

    A task-scoped handle (before 2026-12-25) let two tasks of the same account each log in; the
    school allows one session per account, so every login kicked the other task's session off and
    the two tasks took turns pausing and logging in again — the 「频繁掉线」 loop. One account
    session means one login, reused by all its tasks, and never a second login for a task that can
    simply use the live session."""
    return sha256(_SALT + f"account:{account}".encode()).hexdigest()


def retrieve(job, url):
    if not supported(job["root"]) or not supported(url):
        raise ValueError("公告网址超出认证范围")
    action = "index" if url == INDEX else "read"
    with httpx.Client(trust_env=False, timeout=90) as client:
        result = client.post(SERVICE, json={"handle": session_handle(job["account_id"]),
                             "action": action, "notice": notice_id(url), "limit": job["page_limit"]})
    if result.status_code in (409, 410):
        raise LoginRequired()
    if not result.is_success:
        raise ValueError("学校公告读取失败，请检查下载权限及学校服务")
    return result


def access(job, url, action="cookies"):
    with httpx.Client(trust_env=False, timeout=10) as client:
        result = client.post(SERVICE, json={"handle": session_handle(job["account_id"]),
                                            "action":action, "url":url})
    if result.status_code == 410:
        raise LoginRequired()
    if not result.is_success:
        raise ValueError("学校认证会话不可用")
    return result.json()




def _attachment_links(text):
    """(file id, download address, name) for every non-image file in a notice page's attachment data."""
    result = []
    for match in re.finditer(r"""attsdata=(["'])(.*?)\1""", text, re.S):
        try:
            data = json.loads(html.unescape(match.group(2)))
        except ValueError:
            continue
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("filename") or "").strip()
            file_id = str(item.get("fileUrl") or item.get("id") or "").strip()
            if not name or not file_id:
                continue
            extension = str(item.get("extension") or "").lower()
            mime = str(item.get("mimeType") or "").lower()
            if mime.startswith("image/") or extension in ("jpg", "jpeg", "png", "gif", "bmp", "svg", "webp"):
                continue
            version = str(item.get("v") or "")
            endpoint = "fileDownload.do" if version else "fileUpload.do"
            params = {"method": "download", "fileId": file_id}
            if version:
                params["v"] = version
            created = str(item.get("createdate") or "")[:10]
            if created:
                params["createDate"] = created
            params["filename"] = name
            link = "https://oa.cufe.edu.cn/seeyon/" + endpoint + "?" + urlencode(params, quote_via=quote)
            result.append((file_id, link, name[:200]))
    return result


def attachments(job, url):
    """The files attached to one OA notice, as {download address: file name}.

    The reader remembers the notice page's attachment data from the read that just happened, so
    this asks the reader for that list instead of copying the session's cookies into a separate
    HTTP client and loading the page again. Those copied-cookie requests were answered with the
    school's 「被迫下线」 page seconds after a successful login (2026-12-25)."""
    key = notice_id(url)
    if not key:
        raise ValueError("公告网址超出认证范围")
    with httpx.Client(trust_env=False, timeout=30) as client:
        result = client.post(SERVICE, json={"handle": session_handle(job["account_id"]),
                                            "action": "attachments", "notice": key})
    if result.status_code in (409, 410):
        raise LoginRequired()
    if not result.is_success:
        raise ValueError("学校公告读取失败，请检查下载权限及学校服务")
    try:
        items = result.json().get("attachments", [])
    except ValueError:
        raise ValueError("学校公告附件列表格式异常") from None
    return {str(item["url"]): str(item["name"]) for item in items
            if isinstance(item, dict) and item.get("url") and item.get("name")}


def attachment(job, url, referer):
    """Download one attached file inside the reader's logged-in browser session.

    The download runs through the same browser context that read the notice: no cookie copy, no
    second notice page load per file. The reader refreshes an expired download address from the
    cached notice data and retries once, so a renewed session does not need another login."""
    if not notice_id(referer):
        raise ValueError("公告网址超出认证范围")
    with httpx.Client(trust_env=False, timeout=130) as client:
        result = client.post(SERVICE, json={"handle": session_handle(job["account_id"]),
                                            "action": "download", "url": url, "referer": referer})
    if result.status_code in (409, 410):
        raise LoginRequired()
    if result.status_code == 422:
        raise DownloadBroken(_reader_reason(result, "学校返回的不是附件文件"))
    if not result.is_success:
        raise ValueError("学校公告附件下载失败")
    content = result.content
    name = parse_qs(urlsplit(url).query).get("filename", [""])[0]
    if not file_like(name or url, content):
        # Not the file: an empty body or a page in its place. Keep the page for a new
        # authentication instead of filing the school's answer as a broken document.
        raise DownloadBroken(f"学校返回的不是附件文件（{len(content)} 字节）")
    return content


def release(job):
    if school(job["root"]):
        # Expiry still disposes the context when the reader is offline during cancellation.
        from contextlib import suppress
        with suppress(httpx.RequestError):
            with httpx.Client(timeout=2, trust_env=False) as client:
                client.post(SERVICE, json={"handle": session_handle(job["account_id"]), "action": "close"})


def _fernet():
    key = bytes.fromhex(os.environ["SSAP_DB_SIGNING_KEY"])
    if len(key) != 32:
        raise RuntimeError("SSAP_DB_SIGNING_KEY 须为 32 字节")
    material = hmac.new(key, b"ssap-campus-login", hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def encrypt_password(password):
    return _fernet().encrypt(password.encode())


def decrypt_password(sealed):
    return _fernet().decrypt(bytes(sealed)).decode()


def _call_reader(payload, timeout=65):
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        return client.post(SERVICE, json=payload)


def _reader_reason(response, fallback="学校统一身份认证失败"):
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    return str(detail)[:200] if isinstance(detail, str) and detail else fallback


def _auto_login(job, account, password):
    """Log the school account into the unified authentication with the saved credentials.

    One login serves every collection task of the account: the reader session is keyed by the
    account (``session_handle``), not by one task. Reuses the same reader actions as the
    interactive dialog: open the school page, submit the account and password, then poll until
    the notice list is reached (or the school asks for a verification code, which only a person
    can complete).
    """
    handle = session_handle(job["account_id"])
    root = job["root"]
    bound = False
    try:
        with suppress(httpx.RequestError):
            _call_reader({"handle": handle, "action": "close"}, timeout=5)
        try:
            response = _call_reader({"handle": handle, "action": "open", "root": root, "target": handle})
        except httpx.RequestError:
            return False, "学校认证服务连接失败，请检查服务器网络"
        if not response.is_success:
            return False, _reader_reason(response, "无法打开学校统一身份认证页面")
        view = response.json()
        for _ in range(12):
            stage = view.get("stage")
            if stage == "ready":
                bound = True
                return True, ""
            if stage == "login":
                break
            if stage in ("verify", "list"):
                return False, "学校认证页面状态异常，请重新保存校园账号"
            if stage != "waiting":
                return False, "学校认证页面未就绪，请稍后重试"
            time.sleep(1)
            response = _call_reader({"handle": handle, "action": "poll", "target": handle})
            if not response.is_success:
                return False, _reader_reason(response, "学校认证页面未就绪")
            view = response.json()
        else:
            return False, "连接学校统一身份认证超时"
        if view.get("stage") != "login":
            return False, "未出现学校统一身份认证登录页"
        try:
            response = _call_reader({"handle": handle, "action": "login",
                                     "account": account, "password": password})
        except httpx.RequestError:
            return False, "学校认证服务连接失败，请检查服务器网络"
        if not response.is_success:
            return False, _reader_reason(response, "学校统一身份认证登录失败")
        view = response.json()
        for _ in range(20):
            stage = view.get("stage")
            if stage == "ready":
                bound = True
                return True, ""
            if stage == "verify":
                return False, "学校要求验证码或二次确认，请在任务页完成认证"
            if stage == "login":
                return False, "校园账号或密码错误"
            if stage != "waiting":
                return False, "学校统一身份认证未完成，请稍后重试"
            time.sleep(1)
            response = _call_reader({"handle": handle, "action": "poll", "target": handle})
            if not response.is_success:
                return False, _reader_reason(response, "学校认证页面未就绪")
            view = response.json()
        return False, "学校统一身份认证超时"
    finally:
        if not bound:
            with suppress(httpx.RequestError):
                _call_reader({"handle": handle, "action": "close"}, timeout=5)


def _session_state(job, probe=False):
    """Whether the reader still holds a bound browser session for this account (local check only).

    The session is shared by every collection task of the account, so there is one question per
    account rather than one per task. Never probes OA with the session: a status request from the
    API client every 30s was what forced the school session offline minutes after login
    (2026-12-20, 「被迫下线」)."""
    payload = {"handle": session_handle(job["account_id"]), "action": "status"}
    try:
        response = _call_reader(payload, timeout=12)
    except httpx.RequestError:
        return False
    if not response.is_success:
        return False
    try:
        return bool(response.json().get("alive"))
    except ValueError:
        return False


def _login_attempts(db, campus_account):
    if not campus_account:
        return 0
    return int(db.execute("""SELECT count(*) FROM campus_login_attempts
        WHERE campus_account=%s AND attempted_at > now() - make_interval(mins => %s)""",
        (campus_account, LOGIN_WINDOW_MINUTES)).fetchone()[0])


def _login_attempt_message(campus_account):
    return (f"学校账号 {campus_account} 在 {LOGIN_WINDOW_MINUTES} 分钟内登录尝试已达 {LOGIN_LIMIT} 次上限，"
            "已暂停登录，请稍后再试")


def _resume_waiting_jobs(db, account_id):
    """Send every task of the account that was waiting for authentication back to the queue.

    One live school session serves all of them, so one login (or one live session) unblocks all."""
    return db.execute("""UPDATE web_collections SET state='queued', next_run=now(), message='',
        login_error='', login_retries=0, login_attempt_at=NULL, login_at=now()
        WHERE account_id=%s AND state='paused' AND message=%s RETURNING id""",
        (account_id, WAIT)).fetchall()


def _account_view(db, account_id):
    row = db.execute("""SELECT campus_account, password IS NOT NULL, enabled, status, last_error,
        last_login_at, last_checked_at FROM campus_logins WHERE account_id=%s""", (account_id,)).fetchone()
    waiting = db.execute("""SELECT count(*), coalesce(max(login_retries),0) FROM web_collections
        WHERE account_id=%s AND state='paused' AND message=%s""", (account_id, WAIT)).fetchone()
    last = db.execute("""SELECT login_error FROM web_collections
        WHERE account_id=%s AND state='paused' AND message=%s
        ORDER BY login_retries DESC, id DESC LIMIT 1""", (account_id, WAIT)).fetchone()
    configured = bool(row and row[0].strip() and row[1])
    enabled = bool(row and row[2]) if configured else False
    attempts = _login_attempts(db, row[0]) if configured else 0
    status = "unconfigured"
    last_error = ""
    if configured:
        status = row[3] or "offline"
        last_error = row[4] or ""
        if waiting[0]:
            last_error = (last[0] if last and last[0] else last_error)
            if not enabled:
                status = "offline"
            elif waiting[1] >= RETRY_LIMIT or attempts >= LOGIN_LIMIT:
                status = "error"
            else:
                status = "logging_in"
        elif status != "online":
            status = "offline"
        if status == "online":
            last_error = ""
    return {
        "configured": configured,
        "campus_account": (row[0] if row else "") or "",
        "has_password": bool(configured),
        "enabled": enabled,
        "status": status,
        "last_error": last_error,
        "last_login_at": row[5].isoformat() if row and row[5] else None,
        "last_checked_at": row[6].isoformat() if row and row[6] else None,
        "waiting_jobs": int(waiting[0] or 0),
        "max_retries": int(waiting[1] or 0),
        "retry_limit": RETRY_LIMIT,
        "login_attempts_used": attempts,
        "login_attempt_limit": LOGIN_LIMIT,
        "login_attempt_window_minutes": LOGIN_WINDOW_MINUTES,
    }


def _probe_account(account_id):
    return _session_state({"account_id": account_id})


def _due_login_jobs(db):
    # One automatic login per school account per pass: every task of that account shares the
    # session, so logging in once for each paused task would burn the 3-per-15-minute rule and
    # kick the other task's fresh session off. Retries wait 0s, 5 minutes, then 15 minutes.
    return db.execute("""SELECT DISTINCT ON (l.account_id) j.id, j.account_id, j.root, j.login_retries,
            l.campus_account, l.password
        FROM web_collections j JOIN campus_logins l ON l.account_id=j.account_id
        WHERE j.state='paused' AND j.message=%s
          AND l.enabled AND coalesce(l.campus_account,'')<>'' AND l.password IS NOT NULL
          AND j.login_retries < %s
          AND (SELECT count(*) FROM campus_login_attempts a
               WHERE a.campus_account=l.campus_account
                 AND a.attempted_at > now() - make_interval(mins => %s)) < %s
          AND (j.login_attempt_at IS NULL OR j.login_attempt_at <= now() - CASE j.login_retries
               WHEN 0 THEN interval '0 seconds' WHEN 1 THEN interval '5 minutes'
               ELSE interval '15 minutes' END)
        ORDER BY l.account_id, j.login_attempt_at NULLS FIRST, j.id LIMIT 5""",
        (WAIT, RETRY_LIMIT, LOGIN_WINDOW_MINUTES, LOGIN_LIMIT)).fetchall()


def _try_login(job):
    job_id, account_id, root, retries, campus_account, sealed = job
    if _session_state({"account_id": account_id}):
        # The account is already logged in: reuse that session instead of logging in again.
        with identity.connect() as db:
            resumed = _resume_waiting_jobs(db, account_id)
            db.execute("""UPDATE campus_logins SET status='online', last_error='',
                last_checked_at=now(), last_login_at=coalesce(last_login_at, now())
                WHERE account_id=%s""", (account_id,))
        logger.info("学校账号已有有效会话，采集任务 %s 直接继续（%s 个任务）", job_id, len(resumed))
        return
    try:
        password = decrypt_password(sealed)
    except Exception:
        message = "校园账号密码无法解密，请重新保存"
        with identity.connect() as db:
            db.execute("""UPDATE web_collections SET login_retries=%s, login_attempt_at=now(),
                login_error=%s WHERE account_id=%s AND state='paused' AND message=%s""",
                (RETRY_LIMIT, message, account_id, WAIT))
            db.execute("""UPDATE campus_logins SET status='error', last_error=%s, last_checked_at=now()
                WHERE account_id=%s""", (message, account_id))
        return
    with identity.connect() as db:
        if _login_attempts(db, campus_account) >= LOGIN_LIMIT:
            message = _login_attempt_message(campus_account)
            db.execute("""UPDATE web_collections SET login_error=%s
                WHERE account_id=%s AND state='paused' AND message=%s""",
                (message, account_id, WAIT))
            db.execute("""UPDATE campus_logins SET status='error', last_error=%s, last_checked_at=now()
                WHERE account_id=%s""", (message, account_id))
            logger.warning("采集任务 %s 等待登录窗口：%s", job_id, message)
            return
        attempt_id = db.execute("""INSERT INTO campus_login_attempts(account_id,campus_account,action,outcome)
            VALUES (%s,%s,'auto','running') RETURNING id""", (account_id, campus_account)).fetchone()[0]
        db.execute("""UPDATE web_collections SET login_retries=login_retries+1, login_attempt_at=now(),
            login_error='' WHERE account_id=%s AND state='paused' AND message=%s""",
            (account_id, WAIT))
        db.execute("UPDATE campus_logins SET status='logging_in', last_checked_at=now() WHERE account_id=%s",
                   (account_id,))
    ok, error = _auto_login({"account_id": account_id, "id": job_id, "root": root}, campus_account, password)
    if ok:
        with identity.connect() as db:
            db.execute("UPDATE campus_login_attempts SET outcome='ok' WHERE id=%s", (attempt_id,))
            resumed = _resume_waiting_jobs(db, account_id)
            db.execute("""UPDATE campus_logins SET status='online', last_login_at=now(), last_error='',
                last_checked_at=now() WHERE account_id=%s""", (account_id,))
        logger.info("采集任务 %s 校园账号自动登录成功，恢复 %s 个任务", job_id, len(resumed))
        if not resumed:
            with suppress(httpx.RequestError):
                _call_reader({"handle": session_handle(account_id), "action": "close"}, timeout=2)
    else:
        with identity.connect() as db:
            db.execute("UPDATE campus_login_attempts SET outcome='failed' WHERE id=%s", (attempt_id,))
            db.execute("""UPDATE web_collections SET login_error=%s
                WHERE account_id=%s AND state='paused' AND message=%s""",
                (error[:300], account_id, WAIT))
            row = db.execute("""SELECT coalesce(max(login_retries),0) FROM web_collections
                WHERE account_id=%s AND state='paused' AND message=%s""", (account_id, WAIT)).fetchone()
            attempts = int(row[0] or retries + 1) if row else retries + 1
            status = "error" if attempts >= RETRY_LIMIT or _login_attempts(db, campus_account) >= LOGIN_LIMIT else "logging_in"
            db.execute("""UPDATE campus_logins SET status=%s, last_error=%s, last_checked_at=now()
                WHERE account_id=%s""", (status, error[:300], account_id))
        logger.warning("采集任务 %s 校园账号自动登录失败（%s/%s）：%s", job_id, attempts, RETRY_LIMIT, error)


def _probe_accounts():
    with identity.connect() as db:
        # An account with auto-login switched off is left alone: probe only what would log in again.
        accounts = db.execute("""SELECT account_id, enabled FROM campus_logins
            WHERE enabled AND password IS NOT NULL AND coalesce(campus_account,'')<>''
              AND (status='online' OR EXISTS (SELECT 1 FROM web_collections j WHERE j.account_id=campus_logins.account_id
                   AND j.login_at IS NOT NULL))""").fetchall()
    for account_id, enabled in accounts:
        alive = _probe_account(account_id)
        with identity.connect() as db:
            jobs = db.execute("""SELECT state, daily FROM web_collections WHERE account_id=%s""",
                              (account_id,)).fetchall()
            waiting = db.execute("""SELECT count(*), coalesce(max(login_retries),0) FROM web_collections
                WHERE account_id=%s AND state='paused' AND message=%s""", (account_id, WAIT)).fetchone()
            last = db.execute("""SELECT login_error FROM web_collections
                WHERE account_id=%s AND state='paused' AND message=%s
                ORDER BY login_retries DESC, id DESC LIMIT 1""", (account_id, WAIT)).fetchone()
            waiting_error = last[0] if last and last[0] else ""
            active = any(row[0] in ("queued", "running") or row[1] for row in jobs)
            if alive:
                db.execute("""UPDATE campus_logins SET status='online', last_error='', last_checked_at=now()
                    WHERE account_id=%s""", (account_id,))
            elif waiting[0]:
                if waiting[1] >= RETRY_LIMIT:
                    db.execute("""UPDATE campus_logins SET status='error', last_error=%s,
                        last_checked_at=now() WHERE account_id=%s""",
                        (waiting_error or "自动登录多次失败，请在任务页完成认证", account_id))
                elif enabled:
                    db.execute("""UPDATE campus_logins SET status='logging_in', last_checked_at=now()
                        WHERE account_id=%s""", (account_id,))
                else:
                    db.execute("""UPDATE campus_logins SET status='offline',
                        last_error='学校登录已失效，自动登录已关闭', last_checked_at=now()
                        WHERE account_id=%s""", (account_id,))
            else:
                error = ("学校登录已失效，请重新登录" if enabled and active else
                         "学校登录已失效，自动登录已关闭" if active else "")
                db.execute("""UPDATE campus_logins SET status='offline', last_error=%s,
                    last_checked_at=now() WHERE account_id=%s""", (error, account_id))


def monitor_step():
    """One pass of the campus-account login monitor: retry waiting jobs, then probe live sessions."""
    global _LAST_PROBE
    worked = False
    with identity.connect() as db:
        jobs = _due_login_jobs(db)
    for job in jobs:
        _try_login(job)
        worked = True
    now = time.monotonic()
    if now - _LAST_PROBE >= CHECK_INTERVAL:
        _LAST_PROBE = now
        _probe_accounts()
    return worked


async def login_monitor(stopped):
    while not stopped.is_set():
        try:
            worked = await asyncio.to_thread(monitor_step)
        except OperationalError:
            logger.warning("校园账号登录监测暂时无法连接 PostgreSQL")
            worked = False
        except Exception:  # noqa: BLE001 - logged with its trace; the next round reads on
            logger.exception("校园账号登录监测异常")
            worked = False
        try:
            await asyncio.wait_for(stopped.wait(), timeout=2 if worked else 5)
        except TimeoutError:
            continue


class CampusLogin(BaseModel):
    account: str = Field(default="", max_length=128)
    password: str = Field(default="", max_length=512)
    enabled: bool = True


class Action(BaseModel):
    job: int = Field(gt=0)
    points: list[tuple[int, int]] = Field(default_factory=list, max_length=100)
    dialog: UUID
    action: Literal["open", "login", "challenge", "poll", "close"]


def oa_router(staff_member):
    router = APIRouter()

    @router.post("/api/staff/oa")
    def oa(request: Request, payload: dict, user=Depends(staff_member)):
        if request.headers.get("origin") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "请从智绘学工页面操作")
        if request.url.scheme != "https" and request.url.hostname not in ("localhost", "127.0.0.1"):
            raise HTTPException(403, "学校认证需要 HTTPS 连接")
        try:
            item = Action.model_validate(payload)
        except ValidationError:
            raise HTTPException(422, "认证请求格式错误") from None
        account = user["account_id"]
        handle = sha256(_SALT + identity.session_digest(request) + item.dialog.bytes
                        + str(item.job).encode()).hexdigest()
        with security.connect_as(user) as db:
            row = db.execute("""SELECT root FROM web_collections
                WHERE id=%s AND account_id=%s AND state='paused' AND message=%s""",
                (item.job, account, WAIT)).fetchone()
        if not row or not school(row[0]):
            raise HTTPException(409, "请由采集任务创建人从等待认证的任务继续")
        extra = {}
        override = item.action == "login" and payload.get("override") is True
        if item.action in ("login", "challenge"):
            extra = {k: payload.get(k, "") for k in ("account", "password", "code")}
            if not all(isinstance(v, str) and len(v) <= 512 for v in extra.values()):
                raise HTTPException(422, "认证信息格式错误")
            if override:
                extra["override"] = True
        attempt_id = None
        if item.action == "login":
            campus = extra["account"].strip()
            if not campus or not extra["password"]:
                raise HTTPException(422, "请输入学工号和密码")
            with security.connect_as(user) as db:
                if identity.session_user(db, request, lock=True) != user:
                    raise HTTPException(401, "登录已失效")
                if not override and _login_attempts(db, campus) >= LOGIN_LIMIT:
                    raise HTTPException(429, _login_attempt_message(campus))
                attempt_id = db.execute("""INSERT INTO campus_login_attempts(account_id,campus_account,action,outcome)
                    VALUES (%s,%s,%s,'running') RETURNING id""",
                    (account, campus, 'manual-override' if override else 'manual')).fetchone()[0]
        with httpx.Client(trust_env=False, timeout=65) as client:
            try:
                result = client.post(SERVICE, json={"handle":handle, "action":item.action,
                    "points":item.points, "root":row[0], "target":session_handle(account), **extra})
            except httpx.RequestError:
                if attempt_id:
                    with security.connect_as(user) as db:
                        db.execute("UPDATE campus_login_attempts SET outcome='failed' WHERE id=%s", (attempt_id,))
                raise HTTPException(503, "学校认证服务连接失败，请检查服务器网络") from None
        if not result.is_success:
            if attempt_id:
                with security.connect_as(user) as db:
                    db.execute("UPDATE campus_login_attempts SET outcome='failed' WHERE id=%s", (attempt_id,))
            raise HTTPException(502, "学校认证失败或已超时，请重新打开认证窗口")
        status = result.json()
        if attempt_id:
            outcome = "ok" if status.get("stage") == "ready" else str(status.get("stage") or "")[:40]
            with security.connect_as(user) as db:
                db.execute("UPDATE campus_login_attempts SET outcome=%s WHERE id=%s", (outcome, attempt_id))
        if status.get("stage") == "ready":
            with security.connect_as(user) as db:
                if identity.session_user(db, request, lock=True) != user:
                    raise HTTPException(401, "登录已失效")
                if not db.execute("""SELECT 1 FROM web_collections
                    WHERE id=%s AND account_id=%s AND state='paused' AND message=%s""",
                    (item.job, account, WAIT)).fetchone():
                    raise HTTPException(409, "任务状态已变化")
                _resume_waiting_jobs(db, account)
                db.execute("""UPDATE campus_logins SET status='online',last_login_at=now(),last_error='',
                    last_checked_at=now() WHERE account_id=%s""", (account,))
        return status

    def site_check(request):
        if request.headers.get("origin") != str(request.base_url).rstrip("/"):
            raise HTTPException(403, "请从智绘学工页面操作")
        if request.url.scheme != "https" and request.url.hostname not in ("localhost", "127.0.0.1"):
            raise HTTPException(403, "学校认证需要 HTTPS 连接")

    @router.get("/api/staff/campus-login")
    def read_campus_login(request: Request, user=Depends(staff_member)):
        with security.connect_as(user) as db:
            if identity.session_user(db, request, lock=True) != user:
                raise HTTPException(401, "登录已失效")
            return _account_view(db, user["account_id"])

    @router.put("/api/staff/campus-login")
    def save_campus_login(item: CampusLogin, request: Request, user=Depends(staff_member)):
        site_check(request)
        campus = item.account.strip()
        if not campus:
            raise HTTPException(422, "请输入校园账号（学号或工号）")
        account = user["account_id"]
        with security.connect_as(user) as db:
            if identity.session_user(db, request, lock=True) != user:
                raise HTTPException(401, "登录已失效")
            previous = db.execute("""SELECT campus_account, password, enabled, status
                FROM campus_logins WHERE account_id=%s""", (account,)).fetchone()
            if item.password:
                sealed = encrypt_password(item.password)
            elif previous and previous[1] is not None:
                sealed = bytes(previous[1])
            else:
                raise HTTPException(422, "请输入学校密码")
            changed = (not previous or previous[0] != campus or bool(item.password))
            db.execute("""INSERT INTO campus_logins(account_id,campus_account,password,enabled,status,
                    last_error,last_checked_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,'',now(),now())
                ON CONFLICT(account_id) DO UPDATE SET campus_account=excluded.campus_account,
                    password=excluded.password,enabled=excluded.enabled,
                    status=CASE WHEN %s THEN excluded.status ELSE campus_logins.status END,
                    last_error=CASE WHEN %s THEN '' ELSE campus_logins.last_error END,
                    last_checked_at=now(),updated_at=now()""",
                       (account, campus, sealed, item.enabled,
                        "logging_in" if changed and item.enabled else "offline", changed, changed))
            if changed:
                db.execute("""UPDATE web_collections SET login_retries=0, login_error='',
                    login_attempt_at=NULL WHERE account_id=%s""", (account,))
                close_handle = session_handle(account)
            elif item.enabled and previous and not previous[2]:
                db.execute("""UPDATE web_collections SET login_retries=0, login_error='',
                    login_attempt_at=NULL WHERE account_id=%s AND state='paused' AND message=%s""",
                    (account, WAIT))
            view = _account_view(db, account)
        if changed:
            with suppress(httpx.RequestError):
                _call_reader({"handle": close_handle, "action": "close"}, timeout=2)
        return view

    @router.delete("/api/staff/campus-login")
    def clear_campus_login(request: Request, user=Depends(staff_member)):
        site_check(request)
        account = user["account_id"]
        with security.connect_as(user) as db:
            if identity.session_user(db, request, lock=True) != user:
                raise HTTPException(401, "登录已失效")
            db.execute("DELETE FROM campus_logins WHERE account_id=%s", (account,))
            db.execute("""UPDATE web_collections SET login_retries=0, login_error='',
                login_attempt_at=NULL WHERE account_id=%s""", (account,))
        with suppress(httpx.RequestError):
            _call_reader({"handle": session_handle(account), "action": "close"}, timeout=2)
        with security.connect_as(user) as db:
            if identity.session_user(db, request, lock=True) != user:
                raise HTTPException(401, "登录已失效")
            return _account_view(db, account)

    @router.post("/api/staff/campus-login/check")
    def check_campus_login(request: Request, user=Depends(staff_member)):
        site_check(request)
        account = user["account_id"]
        with security.connect_as(user) as db:
            if identity.session_user(db, request, lock=True) != user:
                raise HTTPException(401, "登录已失效")
            row = db.execute("""SELECT campus_account, password IS NOT NULL, enabled
                FROM campus_logins WHERE account_id=%s""", (account,)).fetchone()
            waiting = db.execute("""SELECT count(*), coalesce(max(login_retries),0) FROM web_collections
                WHERE account_id=%s AND state='paused' AND message=%s""", (account, WAIT)).fetchone()
            last = db.execute("""SELECT login_error FROM web_collections
                WHERE account_id=%s AND state='paused' AND message=%s
                ORDER BY login_retries DESC, id DESC LIMIT 1""", (account, WAIT)).fetchone()
        alive = _session_state({"account_id": account})
        with security.connect_as(user) as db:
            if identity.session_user(db, request, lock=True) != user:
                raise HTTPException(401, "登录已失效")
            if row:
                if alive:
                    db.execute("""UPDATE campus_logins SET status='online', last_error='',
                        last_checked_at=now() WHERE account_id=%s""", (account,))
                elif waiting[0]:
                    if waiting[1] >= RETRY_LIMIT:
                        error = (last[0] if last and last[0] else "自动登录多次失败，请在任务页完成认证")
                        db.execute("""UPDATE campus_logins SET status='error', last_error=%s,
                            last_checked_at=now() WHERE account_id=%s""", (error[:300], account))
                    elif row[2]:
                        db.execute("""UPDATE campus_logins SET status='logging_in',
                            last_checked_at=now() WHERE account_id=%s""", (account,))
                    else:
                        db.execute("""UPDATE campus_logins SET status='offline',
                            last_error='学校登录已失效，自动登录已关闭', last_checked_at=now()
                            WHERE account_id=%s""", (account,))
                else:
                    db.execute("""UPDATE campus_logins SET status='offline', last_error='',
                        last_checked_at=now() WHERE account_id=%s""", (account,))
            return _account_view(db, account)

    return router
