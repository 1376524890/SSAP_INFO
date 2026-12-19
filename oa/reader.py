"""One ephemeral browser context per authenticated SSAP dialog."""
import asyncio
import base64
import re
import os
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Response
from playwright.async_api import BrowserContext, Error, Page, async_playwright

OA = "https://oa.cufe.edu.cn"
AUTH = "https://authserver.cufe.edu.cn"
GATEWAY = "https://ywwg.cufe.edu.cn"
PORTAL = "https://i.cufe.edu.cn"
INDEX = OA + "/seeyon/bulData.do?method=bulIndex"
WIDTH, HEIGHT = 1100, 740
MAX_FILE = 32 * 1024 * 1024
SESSIONS = {}
OPEN = asyncio.Lock()


@dataclass
class Session:
    context: BrowserContext
    page: Page
    started: float = field(default_factory=monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    notices: dict = field(default_factory=dict)
    submitted: bool = False
    bound: bool = False
    root: str = INDEX
    navigation_status: int = 0
    blocked_navigation: bool = False


async def dispose(key, session):
    if SESSIONS.get(key) is session:
        del SESSIONS[key]
        await session.context.close()


async def expire():
    while True:
        await asyncio.sleep(10)
        for key, session in list(SESSIONS.items()):
            if not session.bound and monotonic() - session.started > 900 and not session.lock.locked():
                async with session.lock:
                    await dispose(key, session)


@asynccontextmanager
async def lifespan(app):
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(executable_path=os.environ.get("OA_CHROMIUM", "/usr/bin/chromium"),
                                               args=["--disable-dev-shm-usage"])
        app.state.browser = browser
        cleanup = asyncio.create_task(expire())
        try:
            yield
        finally:
            cleanup.cancel()
            with suppress(asyncio.CancelledError):
                await cleanup
            await browser.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def trusted(url, origin):
    return urlsplit(url)[:2] == urlsplit(origin)[:2]


def login_page(url):
    return trusted(url, AUTH) and urlsplit(url).path.rstrip("/") == "/authserver/login"


def school(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host == "cufe.edu.cn" or host.endswith(".cufe.edu.cn"))


def allowed(url, root):
    return school(url) or trusted(url, root)


def waiting(session):
    url = session.page.url
    if session.blocked_navigation:
        reason = "学校页面跳转到了未授权的站点，已停止跳转"
    elif session.navigation_status >= 400:
        reason = f"学校页面返回 HTTP {session.navigation_status}"
    elif trusted(url, GATEWAY):
        reason = "停留在学校业务网关，尚未完成统一认证跳转"
    elif trusted(url, PORTAL):
        reason = "已到达学校新版门户，正在进入统一身份认证"
    elif trusted(url, AUTH):
        reason = "已到达统一认证平台，尚未识别账号登录表单"
    elif trusted(url, OA):
        reason = "已到达 OA，尚未取得公告列表或统一认证入口"
    elif school(url):
        reason = "已到达学校站点，尚未完成统一身份认证"
    else:
        reason = "学校站点尚未返回可识别的认证页面"
    return {"stage": "waiting", "reason": reason}


def auth_page(session):
    # An OA single sign-on link may open a second browser tab.
    for page in reversed(session.context.pages):
        if login_page(page.url):
            session.page = page
            return page
    return session.page


async def open_session(key, root=INDEX):
    parts = urlsplit(root)
    if parts.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]+\.cufe\.edu\.cn", parts.netloc):
        raise HTTPException(403, "仅允许学校站点")
    async with OPEN:
        if key in SESSIONS or len(SESSIONS) >= 6:
            raise HTTPException(429, "当前认证窗口繁忙，请关闭多余窗口后重试")
        context = await app.state.browser.new_context(
            viewport={"width": WIDTH, "height": HEIGHT}, locale="zh-CN",
            service_workers="block", accept_downloads=True)
        try:
            page = await context.new_page()
            session = Session(context, page, root=root)

            async def scoped_route(route):
                if allowed(route.request.url, root):
                    await route.continue_()
                else:
                    if route.request.is_navigation_request():
                        session.blocked_navigation = True
                    await route.abort()

            def observe(response):
                if response.request.is_navigation_request() and response.frame.parent_frame is None:
                    session.navigation_status = response.status
                    session.blocked_navigation = False

            context.on("response", observe)
            await context.route("**/*", scoped_route)
            await context.route_web_socket("**/*", lambda socket: socket.close())
            context.set_default_timeout(10000)
            page.on("dialog", lambda dialog: dialog.dismiss())
            SESSIONS[key] = session
            return session
        except BaseException:
            await context.close()
            raise


async def navigate(page, url):
    await page.goto(url, wait_until="domcontentloaded", timeout=35000)


async def start(session):
    page = session.page
    await navigate(page, INDEX if trusted(session.root, OA) else session.root)
    # Leave the original redirect chain intact while the gateway initializes.
    if trusted(page.url, OA):
        for _ in range(20):
            if not trusted(page.url, OA) or await page.locator("#listData").count():
                return
            sso = page.get_by_text(re.compile(r"^(统一身份认证(登录)?|统一认证登录|单点登录)$")).first
            if await sso.is_visible():
                await sso.click()
                return
            await page.wait_for_timeout(250)
        if trusted(page.url, OA) and page.url.startswith(INDEX):
            await navigate(page, OA + "/seeyon/")


async def login_form(page):
    password = page.locator('input[type="password"]:visible').first
    if not await password.is_visible():
        tab = page.locator('#userNameLogin_a:visible').first
        if await tab.is_visible():
            await tab.click()
    return password.locator("xpath=ancestor::*[self::form or @id='pwdFromId'][1]")


async def login(session, data):
    page = session.page
    if not login_page(page.url):
        raise HTTPException(409, "未进入学校统一身份认证页面，请重新打开")
    if not data["account"].strip() or not data["password"]:
        raise HTTPException(400, "请输入学工号和密码")
    form = await login_form(page)
    password = form.locator('input[type="password"]:visible').first
    account = form.locator('input[name="username"]:visible, #username:visible, input[type=text]:visible').first
    remember = form.locator('#rememberMe:visible').first
    if await remember.is_visible() and await remember.is_checked():
        await remember.uncheck()
    await account.fill(data["account"].strip())
    await password.fill(data["password"])
    session.submitted = True
    submit = form.locator('#login_submit:visible, button[type=submit]:visible, input[type=submit]:visible, .auth_login_btn:visible').first
    if await submit.count():
        await submit.click()
    else:
        await password.press("Enter")
    await page.wait_for_timeout(800)


async def challenge(page, data):
    if not login_page(page.url):
        raise HTTPException(409, "认证页面已变化，请刷新")
    points = data["points"]
    if any(not (0 <= x < WIDTH and 0 <= y < HEIGHT) for x, y in points):
        raise HTTPException(400, "验证位置超出范围")
    if points:
        await page.mouse.move(*points[0])
        await page.mouse.down()
        try:
            for point in points[1:]:
                await page.mouse.move(*point)
        finally:
            await page.mouse.up()
    if data["code"]:
        code = page.locator('input:focus:visible:not([type=password])')
        if not await code.count():
            raise HTTPException(400, "请点击验证页面中的验证码输入框")
        await code.fill(data["code"])
        await code.press("Enter")
    await page.wait_for_timeout(500)


def parse_rows(rows):
    result = {}
    for handler, title, info in rows:
        match = re.fullmatch(r"""bulView\(['"](-?[0-9]{1,20})['"]\);?""", handler or "")
        if match and title.strip():
            key = match[1]
            result[key] = {"id": key, "title": title.strip()[:180], "info": info[:180]}
    return result


async def portal_login(page):
    """The new portal usually redirects to unified authentication by itself; going to its login
    entry directly keeps the dialog from waiting when the portal page does not redirect."""
    if trusted(page.url, PORTAL) and urlsplit(page.url).path.rstrip("/") != "/login":
        await navigate(page, PORTAL + "/login?service=" + quote(page.url, safe=""))


async def state(session):
    page = auth_page(session)
    if trusted(page.url, PORTAL) and not session.submitted:
        await portal_login(page)
    if login_page(page.url):
        if not session.submitted:
            form = await login_form(page)
            if await form.is_visible() and login_page(page.url):
                return {"stage": "login"}
            return waiting(session)
        image = await page.screenshot(mask=[page.locator('input[type=password]')])
        return {"stage": "verify", "image": base64.b64encode(image).decode()}
    if not trusted(session.root, OA) and trusted(page.url, session.root) and session.submitted:
        if not await page.locator("input[type=password]").count():
            return {"stage": "list"}
    if session.submitted and trusted(page.url, PORTAL):
        # The OA entry redirects through the new portal; once unified authentication is done,
        # go back to the OA index to pick up the session there.
        await navigate(page, INDEX)
    if trusted(page.url, OA):
        if session.submitted and not page.url.startswith(INDEX):
            await navigate(page, INDEX)
        if await page.locator("#listData").count():
            rows = await page.locator("#listData .content_title").evaluate_all(
                """items => items.map(e => [e.getAttribute('onclick'), e.innerText,
                e.closest('.list_infos')?.innerText.split('\\n')[1] || ''])""")
            session.notices = parse_rows(rows)
            if session.notices:
                return {"stage": "list", "items": list(session.notices.values()),
                        "more": await page.get_by_text("更多公告", exact=True).first.is_visible()}
    return waiting(session)


async def read(session, key):
    if not session.bound or not re.fullmatch(r"-?[0-9]{1,20}", key):
        raise HTTPException(403, "请重新认证")
    page = await session.context.new_page()
    try:
        url = OA + "/seeyon/bulData.do?method=bulView&bulId=" + key + "&from=list&spaceType=&spaceId="
        await navigate(page, url)
        if not trusted(page.url, OA):
            raise HTTPException(409, "学校登录已失效，请重新认证")
        button = page.locator("#viewOriginalContentA")
        try:
            await button.wait_for(state="visible")
        except Error:
            if not trusted(page.url, OA) or not page.url.startswith(OA + "/seeyon/bulData.do") or await page.locator("input[type=password]").count():
                raise HTTPException(409, "请重新登录") from None
            raise
        async with page.expect_download(timeout=25000) as pending:
            await button.click()
        download = await pending.value
        path = await download.path()
        if not trusted(download.url, OA) or not path or not 0 < path.stat().st_size <= MAX_FILE:
            raise HTTPException(422, "原件为空、超过 32 MiB 或来源不符")
        content = await asyncio.to_thread(path.read_bytes)
        await download.delete()
        for prefix, mime in [(b"%PDF-", "application/pdf"),
                             (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/msword"),
                             (b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")]:
            if content.startswith(prefix):
                return Response(content, media_type=mime)
        raise HTTPException(422, "原文档格式无法识别，请在学校页面核实")
    finally:
        await page.close()


@app.post("/action")
async def action(data: dict):
    key, command = data["handle"], data["action"]
    session = None
    try:
        async with asyncio.timeout(60):
            session = await open_session(key, data["root"]) if command == "open" else SESSIONS.get(key)
            if not session:
                if command == "close":
                    return {}
                raise HTTPException(410, "本次认证已结束，请重新打开")
            async with session.lock:
                if SESSIONS.get(key) is not session or (not session.bound and monotonic() - session.started > 900):
                    raise HTTPException(410, "本次认证已结束，请重新打开")
                if command == "close":
                    await dispose(key, session)
                    return {}
                if command == "cookies":
                    url = data["url"]
                    if not session.bound or not trusted(url, session.root):
                        raise HTTPException(403, "无权访问")
                    return {c["name"]: c["value"] for c in await session.context.cookies([url])}
                if command == "open":
                    await start(session)
                elif command == "login":
                    await login(session, data)
                elif command == "challenge":
                    await challenge(session.page, data)
                elif command == "read":
                    return await read(session, data["notice"])
                elif command == "index" and session.bound:
                    limit = max(1, data["limit"] - 1) if data["limit"] else 0
                    found = dict(session.notices)
                    while not limit or len(found) <= limit:
                        more = session.page.get_by_text("更多公告", exact=True).first
                        if not await more.is_visible():
                            break
                        previous = list(session.notices)
                        await more.click()
                        for _ in range(20):
                            await session.page.wait_for_timeout(250)
                            view = await state(session)
                            if view["stage"] == "verify":
                                raise HTTPException(409, "请重新登录")
                            if list(session.notices) != previous:
                                break
                        if list(session.notices) == previous:
                            raise HTTPException(422, "公告翻页失败")
                        found.update(session.notices)
                    session.notices = found
                    return {"items": list(found.values())}
                view = await state(session)
                if view["stage"] == "list":
                    target = data["target"]
                    if target in SESSIONS:
                        await dispose(target, SESSIONS[target])
                    del SESSIONS[key]
                    session.bound = True
                    session.started = monotonic()
                    SESSIONS[target] = session
                    return {"stage": "ready"}
                return view
    except (Error, TimeoutError):
        if session and command in ("open", "login"):
            await dispose(key, session)
        message = ("未取得公告原件，请检查原文档下载权限或重新登录" if command == "read"
                   else "学校页面响应异常，请重新打开并检查服务器到学校的连接")
        raise HTTPException(502, message) from None
