"""The worker and the request handler use the same single-process job namespace."""
from hashlib import sha256
from secrets import token_bytes
from typing import Literal
from uuid import UUID
import re
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

import campus_security as security
import identity

_SALT = token_bytes(32)
INDEX = "https://oa.cufe.edu.cn/seeyon/bulData.do?method=bulIndex"
DETAIL = INDEX.replace("bulIndex", "bulView&bulId=")
SUFFIX = "&from=list&spaceType=&spaceId="
WAIT = "等待学校统一身份认证"
SERVICE = "http://oa-reader:8091/action"


class LoginRequired(Exception):
    pass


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


def retrieve(job, url):
    if not supported(job["root"]) or not supported(url):
        raise ValueError("公告网址超出认证范围")
    action = "index" if url == INDEX else "read"
    with httpx.Client(trust_env=False, timeout=65) as client:
        result = client.post(SERVICE, json={"handle": job_key(job["account_id"], job["id"]),
                             "action": action, "notice": notice_id(url), "limit": job["page_limit"]})
    if result.status_code in (409, 410):
        raise LoginRequired()
    if not result.is_success:
        raise ValueError("学校公告读取失败，请检查下载权限及学校服务")
    return result


def access(job, url, action="cookies"):
    with httpx.Client(trust_env=False, timeout=10) as client:
        result = client.post(SERVICE, json={"handle":job_key(job["account_id"], job["id"]),
                                            "action":action, "url":url})
    if result.status_code == 410:
        raise LoginRequired()
    if not result.is_success:
        raise ValueError("学校认证会话不可用")
    return result.json()


def release(job):
    if school(job["root"]):
        # Expiry still disposes the context when the reader is offline during cancellation.
        from contextlib import suppress
        with suppress(httpx.RequestError):
            with httpx.Client(timeout=2, trust_env=False) as client:
                client.post(SERVICE, json={"handle":job_key(job["account_id"], job["id"]), "action":"close"})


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
        if item.action in ("login", "challenge"):
            extra = {k: payload.get(k, "") for k in ("account", "password", "code")}
            if not all(isinstance(v, str) and len(v) <= 512 for v in extra.values()):
                raise HTTPException(422, "认证信息格式错误")
        with httpx.Client(trust_env=False, timeout=65) as client:
            try:
                result = client.post(SERVICE, json={"handle":handle, "action":item.action,
                    "points":item.points, "root":row[0], "target":job_key(account, item.job), **extra})
            except httpx.RequestError:
                raise HTTPException(503, "学校认证服务连接失败，请检查服务器网络") from None
        if not result.is_success:
            raise HTTPException(502, "学校认证失败或已超时，请重新打开认证窗口")
        status = result.json()
        if status.get("stage") == "ready":
            with security.connect_as(user) as db:
                if identity.session_user(db, request, lock=True) != user:
                    raise HTTPException(401, "登录已失效")
                if not db.execute("""UPDATE web_collections SET state='queued',next_run=now(),message=''
                    WHERE id=%s AND account_id=%s AND state='paused' AND message=%s RETURNING id""",
                    (item.job, account, WAIT)).fetchone():
                    raise HTTPException(409, "任务状态已变化")
        return status

    return router
