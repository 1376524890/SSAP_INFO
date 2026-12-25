"""One ephemeral browser context per authenticated SSAP dialog."""
import asyncio
import base64
import json
import logging
import re
import os
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from io import BytesIO
from time import monotonic
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from pypdf import PdfReader
from pypdf.errors import PdfReadError
from fastapi import FastAPI, HTTPException, Response
from playwright.async_api import BrowserContext, Error, Page, Response as BrowserResponse, async_playwright

OA = "https://oa.cufe.edu.cn"
AUTH = "https://authserver.cufe.edu.cn"
GATEWAY = "https://ywwg.cufe.edu.cn"
PORTAL = "https://i.cufe.edu.cn"
INDEX = OA + "/seeyon/bulData.do?method=bulIndex"
NOTICE = PORTAL + "/ywtb-portal/standard/index.html#/notice"
AJAX = OA + "/seeyon/ajax.do?method=ajaxAction&managerName=bulDataManager"
LOG = logging.getLogger("uvicorn.error")
WIDTH, HEIGHT = 1100, 740
MAX_FILE = 32 * 1024 * 1024
MAX_DOWNLOAD = 100 * 1024 * 1024
OFFLINE = ("被迫下线", "与服务器失去连接", "messageTask.clear()")
SESSIONS = {}
OPEN = asyncio.Lock()
LOGIN_LIMIT = 3
LOGIN_WINDOW = 900
LOGIN_ATTEMPTS = {}


def login_allowed(account, override=False):
    """At most three login attempts per school account in 15 minutes (project rule, 2026-12-20).

    ``override`` is only set by the person clicking 「忽略限制，继续登录」 in the manual dialog."""
    now = monotonic()
    recent = [t for t in LOGIN_ATTEMPTS.get(account, []) if now - t < LOGIN_WINDOW]
    if len(recent) >= LOGIN_LIMIT and not override:
        LOGIN_ATTEMPTS[account] = recent
        return False
    recent.append(now)
    LOGIN_ATTEMPTS[account] = recent
    return True


@dataclass
class Session:
    context: BrowserContext
    page: Page
    started: float = field(default_factory=monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    bulletin_response: BrowserResponse | None = None
    login_ok: bool | None = None
    query: dict = field(default_factory=dict)
    notices: dict = field(default_factory=dict)
    notice_files: dict = field(default_factory=dict)
    total: int = 0
    submitted: bool = False
    bound: bool = False
    root: str = INDEX
    navigation_status: int = 0
    blocked_navigation: bool = False
    account: str = ""


async def dispose(key, session):
    if SESSIONS.get(key) is session:
        del SESSIONS[key]
        await session.context.close()


def expired(session):
    # A bound login lasts until the school login expires or it is closed; only an unfinished dialog times out.
    return not session.bound and monotonic() - session.started > 900


async def expire():
    while True:
        await asyncio.sleep(10)
        for key, session in list(SESSIONS.items()):
            if expired(session) and not session.lock.locked():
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


def lost_answer(body, content_type):
    """Whether OA answered with the small page it shows after the login is kicked out."""
    head = body[:4096]
    if "html" not in (content_type or "").lower() and not head.lstrip().lower().startswith(b"<"):
        return False
    text = head.decode("utf-8", "ignore")
    return any(marker in text for marker in OFFLINE)


def login_address(url):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return host == "authserver.cufe.edu.cn" or (host.endswith(".cufe.edu.cn") and "/login" in parts.path.lower())


def notice_key(url):
    parts = urlsplit(url)
    if not trusted(url, OA) or parts.path != "/seeyon/bulData.do":
        return ""
    query = parse_qs(parts.query)
    key = query.get("bulId", [""])[0]
    if query.get("method") != ["bulView"] or not re.fullmatch(r"-?[0-9]{1,20}", key):
        return ""
    return key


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
    LOG.info("School navigation status=%d blocked=%s reason=%s",
             session.navigation_status, session.blocked_navigation, reason)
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
                if trusted(response.url, OA):
                    path = urlsplit(response.url).path
                    if path == "/seeyon/main.do" and "loginok" in response.headers:
                        session.login_ok = response.headers["loginok"].lower() == "ok"
                    if not session.bound and is_bulletin(response.request):
                        session.bulletin_response = response
                    if path in ("/seeyon/openOAPage.do", "/seeyon/login/sso", "/seeyon/main.do",
                                "/seeyon/bulData.do") and response.request.is_navigation_request():
                        LOG.info("OA navigation path=%s status=%d login_ok=%s",
                                 path, response.status, session.login_ok)
                if response.request.is_navigation_request() and response.frame.parent_frame is None:
                    session.navigation_status = response.status
                    session.blocked_navigation = False

            context.on("response", observe)
            await context.route("**/*", scoped_route)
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
    await navigate(page, PORTAL + "/" if trusted(session.root, OA) else session.root)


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
    account = data["account"].strip()
    # The project rule (2026-12-20): never log two different school accounts in at the same time.
    others = [(k, s) for k, s in SESSIONS.items() if s is not session and (s.bound or s.submitted)]
    for other_key, other in others:
        if other.account != account:
            raise HTTPException(429, "已有其他学校账号正在登录或已登录，不允许同时登录多个账号")
    if not login_allowed(account, bool(data.get("override"))):
        raise HTTPException(429, f"学校账号 {account} 在 15 分钟内登录尝试已达 {LOGIN_LIMIT} 次上限，已暂停登录，请稍后再试")
    # One account must have only one live school session: close every older context before logging
    # in again, otherwise two browser contexts keep the same account logged in and the school
    # forces one of them offline (「被迫下线」) mid-collection.
    for other_key, other in others:
        await dispose(other_key, other)
    session.account = account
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


def is_bulletin(request):
    parts = urlsplit(request.url)
    params = parse_qs(parts.query)
    return (request.method == "POST" and trusted(request.url, OA)
            and parts.path == "/seeyon/ajax.do" and params.get("method") == ["ajaxAction"]
            and params.get("managerName") == ["bulDataManager"]
            and parse_qs(request.post_data or "").get("managerMethod") == ["findBulDatas"])


def first_query(body):
    # Keep the dates and filters selected by the school for this session.
    args = parse_qs(body).get("arguments", [])
    if len(args) != 1:
        raise HTTPException(422, "公告查询参数缺失")
    data = json.loads(args[0])
    if not (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict)
            and str(data[0].get("pageNo")) == "1" and str(data[0].get("pageSize")) == "20"):
        raise HTTPException(422, "公告首页参数已变化")
    return data[0]


def parse_page(data, number):
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        raise HTTPException(409, "未取得公告列表，请重新认证")
    size = data.get("size")
    if type(size) is not int or size < 0 or data.get("pageNo") != number:
        raise HTTPException(422, "公告总数或页码异常")
    items = {}
    for row in data["list"]:
        if not isinstance(row, dict):
            raise HTTPException(422, "公告记录格式异常")
        key = str(row.get("id"))
        title = row.get("title")
        if not re.fullmatch(r"-?[0-9]{1,20}", key) or not isinstance(title, str) or not title.strip():
            raise HTTPException(422, "公告编号或标题缺失")
        info = f"{row.get('publishDate') or ''} {row.get('showPublishName') or ''}"
        items[key] = {"id": key, "title": title.strip()[:180], "info": info.strip()[:180]}
    if len(items) != len(data["list"]) or len(items) != min(20, size - 20 * (number - 1)):
        raise HTTPException(422, "公告分页数量异常")
    return size, items


async def index(session, limit):
    # The queue counts the root and needs one extra item to detect truncation.
    target = min(limit, session.total) if limit else session.total
    found = dict(session.notices)
    number = 1
    while len(found) < target:
        number += 1
        query = dict(session.query, pageNo=number)
        response = await session.context.request.post(
            AJAX, headers={"RequestType": "AJAX", "Referer": session.page.url, "Origin": OA},
            form={"managerMethod": "findBulDatas", "arguments": json.dumps([query])},
            max_redirects=0, timeout=10000)
        try:
            LOG.info("OA page=%d status=%d", number, response.status)
            if response.status != 200:
                raise HTTPException(409 if response.status in (301, 302, 303, 307, 308, 401, 403)
                                    else 502, "公告分页请求失败")
            total, items = parse_page(await response.json(), number)
        finally:
            await response.dispose()
        if total != session.total or found.keys() & items.keys():
            raise HTTPException(422, "公告列表已变化或分页重复，请重新采集")
        found.update(items)
    return {"items": list(found.values())[:target]}


async def oa_state(session, page):
    if trusted(page.url, PORTAL):
        # Do not interrupt the portal callback before it finishes setting its own session.
        if urlsplit(page.url).path != urlsplit(NOTICE).path:
            return waiting(session)
        if urlsplit(page.url).fragment.split("?")[0] != "/notice":
            await navigate(page, NOTICE)
            return {"stage": "waiting", "reason": "正在打开门户通知公告"}
        more = page.locator(".notice-card .sys_title:visible").filter(
            has_text=re.compile(r"^\s*学校公文\s*更多\s*$")).locator("a")
        if not await more.is_visible():
            return {"stage": "waiting", "reason": "正在等待门户显示学校公文入口"}
        async with page.expect_popup() as popup:
            await more.click()
        session.page = await popup.value
        return waiting(session)
    response = session.bulletin_response
    parts = urlsplit(page.url)
    if not (trusted(page.url, OA) and parts.path == "/seeyon/bulData.do"
            and parse_qs(parts.query).get("method") == ["bulIndex"] and response
            and response.frame.page is page):
        return waiting(session)
    LOG.info("OA page=1 status=%d login_ok=%s", response.status, session.login_ok)
    if session.login_ok is False or response.status != 200:
        raise HTTPException(409, "学校公告授权失败")
    session.query = first_query(response.request.post_data)
    session.total, session.notices = parse_page(await response.json(), 1)
    LOG.info("OA list total=%d count=%d", session.total, len(session.notices))
    return {"stage": "list"}


async def portal_login(page):
    """The new portal usually redirects to unified authentication by itself; going to its login
    entry directly keeps the dialog from waiting when the portal page does not redirect."""
    if trusted(page.url, PORTAL) and urlsplit(page.url).path.rstrip("/") != "/login":
        await navigate(page, PORTAL + "/login?service=" + quote(page.url, safe=""))


async def state(session):
    page = auth_page(session)
    if trusted(page.url, PORTAL) and not session.submitted and not trusted(session.root, OA):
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
    if trusted(session.root, OA):
        return await oa_state(session, page)
    return waiting(session)


WPS = "https://wps.cufe.edu.cn"
PRINT_PATH = "/weboffice/office/print.html"
HTML_PRINT = OA + "/seeyon/common/print/print.jsp"


def checked_pdf(content, count, exact=True):
    if not content.startswith(b"%PDF-") or len(content) > MAX_FILE:
        raise HTTPException(422, "打印文件格式错误或超过 32 MiB")
    try:
        reader = PdfReader(BytesIO(content), strict=True)
    except PdfReadError:
        raise HTTPException(422, "打印文件无法解析") from None
    encrypted = reader.is_encrypted
    if encrypted:
        try:
            reader.decrypt("")
        except Exception:
            LOG.warning("OA PDF check failed: encrypted and not decryptable")
            raise HTTPException(422, "打印文件加密或页数不完整") from None
    try:
        pages = len(reader.pages)
    except Exception:
        pages = -1
    if pages != count:
        LOG.warning("OA PDF pages=%s expected=%s exact=%s encrypted=%s bytes=%d",
                    pages, count, exact, encrypted, len(content))
        if exact:
            raise HTTPException(422, "打印文件加密或页数不完整")
    if not 1 <= pages <= 400:
        raise HTTPException(422, "打印文件加密或页数不完整")
    return Response(content, media_type="application/pdf")


async def html_print(popup):
    await popup.wait_for_url(HTML_PRINT + "*", timeout=10000)
    if popup.url.split("?")[0].split("#")[0] != HTML_PRINT:
        raise HTTPException(422, "公告打印页来源异常")
    table = popup.locator("#htmlContentDiv #col-contentTable.body-detail-HTML")
    await table.wait_for(state="visible")
    text = (await table.inner_text()).strip()
    if not text or len(text.encode()) > MAX_FILE:
        raise HTTPException(422, "打印页正文为空或过大")
    return Response(text.encode(), headers={"Content-Type": "text/plain"})


async def image_pdf(context, images, count):
    # Only rendered print sheets enter this isolated page. Do not copy scripts or external URLs.
    if len(images) != count or not all(src.startswith("data:image/png;base64,") for src in images):
        raise HTTPException(422, "打印页面不完整")
    if sum(map(len, images)) > 4 * MAX_FILE:
        raise HTTPException(422, "打印页面过大")
    output = await context.new_page()
    try:
        await output.set_content("""<style>@page{size:A4;margin:0}
            body{margin:0}img{display:block;object-fit:contain;width:210mm;height:296.9mm}
            img+img{break-before:page}</style>""")
        await output.evaluate("""async sources => {
            for (const src of sources) {
                const img = document.createElement('img');
                img.src = src;
                await img.decode();
                document.body.append(img);
            }
        }""", images)
        pdf = await output.pdf(prefer_css_page_size=True, print_background=True)
        return checked_pdf(pdf, count)
    finally:
        await output.close()


# Only read full-sized sheets in the authorized WPS print view.
# The normal print flow runs in the headless reader, without choosing a physical printer.
PRINT_SHEETS = """
count => {
    const sheets = [...document.querySelectorAll('img,canvas')].filter(e =>
        (e.naturalWidth || e.width) >= 300 && (e.naturalHeight || e.height) >= 300);
    if (sheets.length !== count) return null;
    const result = [];
    let bytes = 0;
    for (const sheet of sheets) {
        if (sheet.tagName === 'IMG' && (!sheet.complete || !sheet.naturalWidth)) return null;
        const c = document.createElement('canvas');
        c.width = sheet.naturalWidth || sheet.width;
        c.height = sheet.naturalHeight || sheet.height;
        if (c.width * c.height > 30000000) return null;
        c.getContext('2d').drawImage(sheet, 0, 0);
        const src = c.toDataURL('image/png');
        bytes += src.length;
        if (bytes > 134217728) return null;
        result.push(src);
    }
    return result;
}
"""


async def wps_print(page, viewer):
    await viewer.get_by_text("打印设置", exact=True).wait_for(state="visible")
    inputs = await viewer.locator("input").evaluate_all(
        "els => els.map(e => ({type: e.type, value: e.value, id: e.id, name: e.name, cls: e.className}))")
    value = next((item["value"] for item in inputs
                  if re.fullmatch(r"\s*\d+\s*/\s*\d+\s*", item.get("value") or "")), "")
    count = int(value.split("/")[-1]) if value else 0
    try:
        visible_text = await viewer.locator("body").inner_text()
    except Error:
        visible_text = ""
    if not 1 <= count <= 400:
        match = re.search(r"页面\s*[:：]\s*\d+\s*/\s*(\d+)", visible_text)
        count = int(match[1]) if match else 0
    if not 1 <= count <= 400:
        LOG.warning("OA WPS page count missing frame=%s inputs=%s text=%s",
                    short_url(viewer.url), json.dumps(inputs, ensure_ascii=False)[:1200],
                    visible_text[:600].replace("\n", " | "))
        raise HTTPException(422, "无法确认 WPS 总页数或超过 400 页")
    all_option = viewer.get_by_text("全部", exact=True)
    try:
        await all_option.click(timeout=5000)
    except Error as error:
        LOG.warning("OA WPS all click fallback=%s", str(error)[:300].replace("\n", " | "))
        await all_option.evaluate("e => e.click()")
    LOG.info("OA WPS print range=all pages=%d", count)
    exact_pages = "/weboffice/office/w/" not in urlsplit(viewer.url).path
    responses = []

    # WPS can clear print sheets immediately after the browser's print event.
    # Preserve the rendered sheets only inside the corresponding print frame.
    await page.add_init_script(script="""
        if (location.origin === 'https://wps.cufe.edu.cn' &&
            location.pathname === '/weboffice/office/print.html') {
            addEventListener('beforeprint', () => {
                window.ssapPrintSheets = (""" + PRINT_SHEETS + """)(""" + str(count) + """);
            }, {once: true});
        }
    """)

    def observe(response):
        if (response.status == 200 and trusted(response.url, WPS)
                and response.headers.get("content-type", "").split(";")[0] == "application/pdf"):
            responses.append(response)

    page.on("response", observe)
    try:
        next_button = viewer.get_by_role("button", name="下一步", exact=True)
        try:
            await next_button.click(timeout=8000)
        except Error as error:
            LOG.warning("OA WPS next click retry actionability=%s", str(error)[:600].replace("\n", " | "))
            await next_button.evaluate("e => e.click()")
        deadline = monotonic() + 22
        invalid = None
        while monotonic() < deadline:
            if responses:
                response = responses.pop(0)
                content = await response.body()
                if int(response.headers.get("content-length", "0")) > MAX_FILE:
                    invalid = HTTPException(422, "打印文件超过 32 MiB")
                    continue
                try:
                    return checked_pdf(content, count, exact_pages)
                except HTTPException as error:
                    invalid = error
                    LOG.warning("OA WPS export invalid url=%s type=%s len=%d body=%s",
                                short_url(response.url), response.headers.get("content-type"),
                                len(content),
                                content[:700].decode("utf-8", "replace").replace("\n", " "))
                    if "/export/download/" in urlsplit(response.url).path:
                        try:
                            direct = await page.context.request.get(
                                response.url, headers={"Referer": viewer.url})
                            raw = await direct.body()
                            LOG.warning("OA WPS direct export status=%d type=%s len=%d head=%r",
                                        direct.status, direct.headers.get("content-type"),
                                        len(raw), raw[:24])
                            return checked_pdf(raw, count, exact_pages)
                        except HTTPException as direct_error:
                            invalid = direct_error
                        except Error:
                            pass
                    continue
            for frame in page.frames:
                if trusted(frame.url, WPS) and urlsplit(frame.url).path == PRINT_PATH:
                    images = await frame.evaluate(
                        "count => window.ssapPrintSheets || (" + PRINT_SHEETS + ")(count)", count)
                    if images:
                        return await image_pdf(page.context, images, count)
            await asyncio.sleep(0.2)
        if invalid:
            raise invalid
        raise HTTPException(422, "WPS 未返回完整的全部页打印文件")
    finally:
        page.remove_listener("response", observe)


def short_url(url):
    parts = urlsplit(url)
    return f"{parts.hostname}{parts.path}"


async def print_notice(page, button, popups):
    traffic = []

    def note_response(response):
        if response.status >= 400 or response.request.resource_type in ("xhr", "fetch"):
            traffic.append(f"{response.status} {response.request.method} {short_url(response.url)}")

    page.on("response", note_response)
    try:
        LOG.info("OA print control html=%s", (await button.evaluate("e => e.outerHTML"))[:300])
        await button.evaluate("""e => {
            if (window.__ssapOpenHooked) return;
            window.__ssapOpenHooked = true;
            window.__ssapOpens = [];
            const original = window.open;
            window.open = function(...args) {
                try {
                    const opened = original.apply(this, args);
                    window.__ssapOpens.push([String(args[0] || '').slice(0, 200), !!opened]);
                    return opened;
                } catch (error) {
                    window.__ssapOpens.push(['error', String(error)]);
                    throw error;
                }
            };
        }""")
    except Error:
        pass
    target = button.locator("a, button, [onclick], input[type=button], input[type=submit]").first
    await (target if await target.count() else button).click()
    deadline = monotonic() + 20
    while monotonic() < deadline:
        pages = [page] + [p for p in page.context.pages if p is not page and not p.is_closed()]
        for candidate in pages:
            if trusted(candidate.url, OA) and urlsplit(candidate.url).path == "/seeyon/common/print/print.jsp":
                return await html_print(candidate)
        for candidate in pages:
            for frame in candidate.frames:
                if not trusted(frame.url, WPS):
                    continue
                try:
                    visible = await frame.get_by_text("打印设置", exact=True).is_visible()
                except Error:
                    visible = False
                if visible:
                    LOG.info("OA WPS viewer frame=%s", short_url(frame.url))
                    try:
                        return await wps_print(candidate, frame)
                    except (HTTPException, Error, TimeoutError) as error:
                        LOG.warning("OA WPS print failed frame=%s error=%s traffic=%s",
                                    short_url(frame.url), str(error)[:200], traffic[-15:])
                        raise
        await asyncio.sleep(0.2)
    details = []
    for frame in page.frames:
        try:
            labels = await frame.locator("button:visible, a:visible, input[type=button]:visible, [onclick]:visible").evaluate_all(
                """els => els.map(e => (e.innerText || e.value || '').trim().slice(0, 20))
                    .filter(t => t.includes('打印') || t.includes('下一步') || t.includes('全部')).slice(0, 12)""")
        except Error:
            labels = []
        try:
            words = (await frame.locator("body").inner_text(timeout=800)).replace("\n", " ")[:60]
        except Error:
            words = ""
        details.append(f"{short_url(frame.url)}={labels}|{words!r}")
    try:
        source = await page.evaluate("""() => ({
            printResult: typeof printResult === 'function' ? printResult.toString() : 'undefined',
            impl: typeof _printResult === 'function' ? _printResult.toString() : 'undefined',
            opens: window.__ssapOpens || []
        })""")
    except Error:
        source = {}
    LOG.warning("OA print not found popups=%s frames=%s function=%s traffic=%s",
                [short_url(p.url) for p in popups], details,
                json.dumps(source, ensure_ascii=False)[:1800], traffic[-15:])
    raise HTTPException(422, "未识别到 OA 网页打印或 WPS 打印设置")


DOCUMENT_TYPES = ("doc", "docx", "dot", "dotx", "wps", "pdf", "xls", "xlsx", "ppt", "pptx", "txt", "rtf")
IMAGE_TYPES = ("jpg", "jpeg", "png", "gif", "bmp", "svg", "webp")
# What the platform's campus_tasks.accepts for a read: the bytes decide the real kind afterwards.
ORIGINAL_TYPES = ((b"%PDF-", "application/pdf"),
                  (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/msword"),
                  (b"PK\x03\x04", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))


def attsdata_links(html_text):
    """Every non-image attachment in a notice page's attachment data, as the platform reads it
    (campus_oa._attachment_links): (file id, address, name).

    All non-image files are listed, not only the four Office/PDF kinds: a notice may carry a
    .zip, .rar, .xlsm, .wps or a video, and leaving them out here would silently lose them."""
    import html as html_module
    result = []
    for match in re.finditer(r"""attsdata=(["'])(.*?)\1""", html_text, re.S):
        try:
            data = json.loads(html_module.unescape(match.group(2)))
        except ValueError:
            continue
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("filename") or "").strip()
            file_id = str(item.get("fileUrl") or item.get("id") or "").strip()
            extension = str(item.get("extension") or "").lower().lstrip(".")
            mime = str(item.get("mimeType") or "").lower()
            if not name or not file_id or extension in IMAGE_TYPES or mime.startswith("image/"):
                continue
            version = str(item.get("v") or "")
            params = {"method": "download", "fileId": file_id}
            if version:
                params["v"] = version
            created = str(item.get("createdate") or "")[:10]
            if created:
                params["createDate"] = created
            params["filename"] = name
            link = OA + "/seeyon/" + ("fileDownload.do" if version else "fileUpload.do") + "?" + urlencode(params, quote_via=quote)
            result.append((file_id, link, name[:200]))
    return result


async def refresh_links(session, key):
    """Read one notice page for its current attachment addresses (the version token in an address
    belongs to the login session that rendered the page)."""
    page = await session.context.new_page()
    try:
        await navigate(page, OA + "/seeyon/bulData.do?method=bulView&bulId=" + key
                       + "&from=list&spaceType=&spaceId=")
        if not trusted(page.url, OA) or login_address(page.url):
            raise HTTPException(409, "学校登录已失效，请重新认证")
        content = await page.content()
        if lost_answer(content.encode("utf-8", "ignore"), "text/html"):
            raise HTTPException(409, "学校登录已失效，请重新认证")
        return attsdata_links(content)
    finally:
        await page.close()


async def attachments_action(session, key):
    """The attachment list of a notice, from the page that was just read.

    ``read`` stores the notice page's attachment data in the session, so reading a notice gives
    its body and its complete attachment list from one page load; the platform no longer loads
    the page again with copied cookies (that request was answered with 「被迫下线」)."""
    if not session.bound or not isinstance(key, str) or not re.fullmatch(r"-?[0-9]{1,20}", key):
        raise HTTPException(403, "请重新认证")
    links = session.notice_files.get(key)
    if links is None:
        links = await refresh_links(session, key)
        session.notice_files[key] = links
    return {"attachments": [{"id": item_id, "url": url, "name": name} for item_id, url, name in links]}


async def download_action(session, data):
    """Download one attachment inside the browser context that holds the school login.

    Uses the context's own request client, so cookies, redirects and the login session stay in the
    same place as the page read; a stale address is refreshed from the cached notice data once."""
    if not session.bound:
        raise HTTPException(403, "请重新认证")
    url = str(data.get("url") or "")
    referer = str(data.get("referer") or "")
    if not trusted(url, OA) or not trusted(referer, OA):
        raise HTTPException(403, "无权访问")
    key = notice_key(referer)

    async def fetch(link):
        response = await session.context.request.get(
            link, headers={"Referer": referer}, timeout=120000, max_redirects=5)
        return response, await response.body()

    response, body = await fetch(url)
    if response.status in (401, 403) or login_address(response.url) or lost_answer(
            body, response.headers.get("content-type", "")):
        raise HTTPException(409, "学校登录已失效，请重新认证")
    if response.status not in (200, 206) and key:
        links = session.notice_files.get(key)
        if links is None:
            links = await refresh_links(session, key)
            session.notice_files[key] = links
        file_id = parse_qs(urlsplit(url).query).get("fileId", [""])[0]
        fresh = next((address for item_id, address, _ in links if item_id == file_id), "")
        if fresh and fresh != url:
            response, body = await fetch(fresh)
            if response.status in (401, 403) or login_address(response.url) or lost_answer(
                    body, response.headers.get("content-type", "")):
                raise HTTPException(409, "学校登录已失效，请重新认证")
    if response.status not in (200, 206):
        raise HTTPException(422, f"下载地址返回 HTTP {response.status}")
    if not school(response.url):
        raise HTTPException(422, "附件跳转到非学校地址")
    if not body or len(body) > MAX_DOWNLOAD:
        raise HTTPException(422, "附件为空或超过 100 MiB")
    return Response(body, media_type=response.headers.get("content-type") or "application/octet-stream")


async def original_document(page, button, why):
    """The notice's own document, downloaded with the page's session.

    A notice whose body is an embedded Office document (the online viewer) shows 「查看原文」 but
    no print control; and some notices open with neither control. In both cases the body is a file
    in the page's attachment data, and reading that file is the notice. The first document in the
    data that comes back as a real file is returned; when none does, the caller's own verdict stands
    and the page's shape is logged for the next look."""
    candidates = []
    try:
        candidates += [link for _, link, _ in attsdata_links(await page.content())]
        if await button.count():
            # 「查看原文」 is usually a script link; when it is a file address, that is the body.
            href = ((await button.get_attribute("href")) or "").strip()
            if href.startswith("/"):
                href = OA + href
            if href.startswith(OA + "/seeyon/") and ("fileDownload" in href or "fileUpload" in href):
                candidates.insert(0, href)
    except Error:
        pass
    for link in candidates[:6]:
        try:
            response = await page.context.request.get(link, headers={"Referer": page.url}, timeout=30000)
        except Error:
            continue
        body = await response.body()
        if response.ok and 0 < len(body) <= MAX_FILE:
            # The platform names the file from these bytes (campus_files.kind_of); it only needs one
            # of the four content types it knows.
            mime = next((mime for mark, mime in ORIGINAL_TYPES if body.startswith(mark)), "")
            if mime:
                LOG.info("OA original document taken from attsdata link=%s bytes=%d type=%s", short_url(link), len(body), mime)
                return Response(body, media_type=mime)
    await log_page_shape(page, why, candidates)
    return None


async def log_page_shape(page, why, candidates):
    """What a notice page showed when no known control did: for the log, to recognise the shape next time."""
    details = []
    try:
        for frame in page.frames[:8]:
            try:
                labels = await frame.locator("button:visible, a:visible, input[type=button]:visible, [onclick]:visible").evaluate_all(
                    "els => els.map(e => (e.innerText || e.value || '').trim().slice(0, 16)).filter(Boolean).slice(0, 24)")
            except Error:
                labels = []
            try:
                words = (await frame.locator("body").inner_text(timeout=800)).replace("\n", " ")[:120]
            except Error:
                words = ""
            details.append(f"{short_url(frame.url)}={labels}|{words!r}")
        try:
            frames = await page.evaluate("() => [...document.querySelectorAll('iframe')].map(f => f.id + ':' + f.src.slice(0, 120))")
        except Error:
            frames = []
    except Error:
        frames = []
    LOG.warning("OA read without a known control why=%s frames=%s candidates=%s shape=%s",
                why, frames, [short_url(link) for link in candidates[:6]], json.dumps(details, ensure_ascii=False)[:1600])


async def read(session, key):
    if not session.bound or not re.fullmatch(r"-?[0-9]{1,20}", key):
        raise HTTPException(403, "请重新认证")
    page = await session.context.new_page()
    popups = []
    page.on("popup", lambda popup: popups.append(popup))
    page.on("pageerror", lambda error: LOG.warning("OA page error=%s", str(error)[:200]))
    page.on("console", lambda message: LOG.warning("OA console=%s", message.text[:200]) if message.type == "error" else None)
    try:
        url = OA + "/seeyon/bulData.do?method=bulView&bulId=" + key + "&from=list&spaceType=&spaceId="
        await navigate(page, url)
        if not trusted(page.url, OA) or login_address(page.url):
            raise HTTPException(409, "学校登录已失效，请重新认证")
        if lost_answer((await page.content()).encode("utf-8", "ignore"), "text/html"):
            raise HTTPException(409, "学校登录已失效，请重新认证")
        printer = page.locator(".head_title_print:visible").filter(has_text="打印")
        button = page.locator("#viewOriginalContentA:visible")
        try:
            await printer.or_(button).first.wait_for(state="visible")
        except Error as wait_error:
            if not trusted(page.url, OA) or not page.url.startswith(OA + "/seeyon/bulData.do") or await page.locator("input[type=password]").count():
                raise HTTPException(409, "请重新登录") from None
            # No print control and no 「查看原文」 in time (2026-12-22: four of fifteen notices the
            # dashboard could not read). The body may still be a file in the page's data.
            original = await original_document(page, button, "controls missing")
            if original is None:
                raise wait_error
            result = original
        else:
            if await printer.is_visible():
                result = await print_notice(page, printer, popups)
            elif await page.locator("iframe#officeEditorFrame, iframe#officeTransIframe1").count():
                # The body is shown in the online Office viewer with no print control (2026-12-22: eleven
                # of fifteen unreadable notices). Read the viewer's file instead of refusing the page.
                original = await original_document(page, button, "embedded viewer")
                if original is None:
                    raise HTTPException(422, "内嵌文档未提供打印入口")
                result = original
            else:
                async with page.expect_download(timeout=25000) as pending:
                    await button.click()
                download = await pending.value
                path = await download.path()
                if not trusted(download.url, OA) or not path or not 0 < path.stat().st_size <= MAX_FILE:
                    raise HTTPException(422, "原件为空、超过 32 MiB 或来源不符")
                content = await asyncio.to_thread(path.read_bytes)
                await download.delete()
                for prefix, mime in ORIGINAL_TYPES:
                    if content.startswith(prefix):
                        result = Response(content, media_type=mime)
                        break
                else:
                    raise HTTPException(422, "原文档格式无法识别，请在学校页面核实")
        # Capture the notice's complete attachment list now, while this page is still open: the
        # platform then gets body and attachments from one page load instead of reloading it.
        try:
            session.notice_files[key] = attsdata_links(await page.content())
        except Error:
            session.notice_files.setdefault(key, [])
        return result
    finally:
        for popup in popups:
            if not popup.is_closed():
                await popup.close()
        await page.close()


@app.post("/action")
async def action(data: dict):
    key, command = data["handle"], data["action"]
    session = None
    timeout = 180 if command == "download" else 90 if command in ("read", "attachments") else 60
    try:
        async with asyncio.timeout(timeout):
            if command == "status":
                session = SESSIONS.get(key)
                if not session or not session.bound or expired(session):
                    return {"alive": False}
                # Local presence only. Do not send a probe request to OA from this API context:
                # it invalidated the school session shortly after login (2026-12-20 被迫下线).
                return {"alive": True}
            session = await open_session(key, data["root"]) if command == "open" else SESSIONS.get(key)
            if not session:
                if command == "close":
                    return {}
                raise HTTPException(410, "本次认证已结束，请重新打开")
            async with session.lock:
                if SESSIONS.get(key) is not session or expired(session):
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
                elif command == "attachments":
                    return await attachments_action(session, data.get("notice"))
                elif command == "download":
                    return await download_action(session, data)
                elif command == "index" and session.bound:
                    return await index(session, data["limit"])
                view = await state(session)
                if view["stage"] == "list":
                    target = data.get("target") or key
                    if target != key and target in SESSIONS:
                        await dispose(target, SESSIONS[target])
                    if target != key:
                        del SESSIONS[key]
                    session.bound = True
                    session.started = monotonic()
                    SESSIONS[target] = session
                    return {"stage": "ready"}
                return view
    except (json.JSONDecodeError, UnicodeDecodeError):
        LOG.warning("OA invalid response action=%s", command)
        raise HTTPException(409, "公告数据无效，请重新认证") from None
    except HTTPException as exc:
        LOG.warning("OA action=%s status=%d reason=%s", command, exc.status_code, exc.detail)
        raise
    except (Error, TimeoutError) as exc:
        LOG.warning("OA action=%s error=%s", command, type(exc).__name__)
        if session and command in ("open", "login"):
            await dispose(key, session)
        message = ("未取得公告正文，请检查学校打印权限或重新登录" if command == "read"
                   else "学校页面响应异常，请重新打开并检查服务器到学校的连接")
        raise HTTPException(502, message) from None
