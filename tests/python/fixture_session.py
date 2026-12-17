"""Login inside the legacy test suite's uncommitted fixture transaction."""
from fastapi import Request, Response

import identity


def login(db, username, password):
    uid, role = identity.authenticate(db, username, password)
    response = Response()
    identity.issue_session(db, uid, Request({"type": "http", "headers": []}), response, role)
    cookie = response.headers["set-cookie"].split(";")[0].encode()
    request = Request({"type": "http", "headers": [(b"cookie", cookie)]})
    principal = identity.session_user(db, request)
    if not principal:
        raise RuntimeError("测试账号登录失败")
    return principal
