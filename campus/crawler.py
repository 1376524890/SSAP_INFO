"""Read public HTML inside one explicitly selected directory."""
from pathlib import PurePosixPath
from campus.files import FORMATS, MAX_FILE
from functools import lru_cache
import ipaddress
import posixpath
import re
import socket
import time
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote, quote, parse_qsl, urlencode
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import (BeautifulSoup, Comment, Declaration, Doctype, NavigableString, ParserRejectedMarkup,
                 ProcessingInstruction, Tag)
from campus.version_payload import parse_date

BOT = "SSAPCollector"
MAX_BYTES = 4 * 1024 * 1024
# Characters a page needs in its main area before it is offered as material.
MIN_TEXT = 30
# Article bodies as the common campus content systems mark them. VSB numbers its ids (vsb_content_4_1091).
BODY = ('article, .v_news_content, .wp_articlecontent, #vsb_content, [id^="vsb_content_"], .article-content, '
        '.TRS_Editor, #zoom, [itemprop="articleBody"]')
TITLES = ('.arti_title, .article-title, .news_title, h2.title, article h1', 'h1')
HEADINGS = ('h1', 'h2', 'h3', 'h4')
BLOCKS = {'address', 'article', 'aside', 'blockquote', 'center', 'dd', 'details', 'div', 'dl', 'dt', 'fieldset',
          'figcaption', 'figure', 'form', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'li', 'main', 'ol', 'p',
          'pre', 'section', 'summary', 'table', 'tbody', 'thead', 'tfoot', 'tr', 'ul'}
# Class and id tokens of page furniture, matched as whole tokens: `heading` is not `head`.
FURNITURE = {'nav', 'navbar', 'navigation', 'menu', 'submenu', 'crumb', 'crumbs', 'breadcrumb', 'breadcrumbs',
             'footer', 'foot', 'copyright', 'banner', 'carousel', 'sidebar', 'header', 'head', 'login', 'search',
             'pager', 'pagination', 'pages'}
NON_TEXT = (Comment, Declaration, Doctype, ProcessingInstruction)
TOKEN = re.compile(r'[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+')
HIDDEN = re.compile(r'display\s*:\s*none|visibility\s*:\s*hidden', re.I)
TRAIL = re.compile(r'^\s*(?:您现在|您当前|您|你|当前|现在|所在)?(?:的)?(?:位置|路径)\s*[:：]')
STEP = re.compile(r'^\s*(?:上|下)一[篇个条页部]?\S{0,4}\s*[:：]')
PAGER = re.compile(r'共\d+页|首页.*(?:上页|下页|尾页|末页)|(?:上页|下页).*首页')
# Dates, times, counts and separators say nothing: they do not make a page an article.
SILENT = re.compile(r'[\d\s./:：年月日时秒分,，、;；|｜>》»›<‹\-—–_…·()（）\[\]【】]*')
ZERO = dict.fromkeys(map(ord, '\u200b\u200c\u200d\ufeff'))


# The campus content system (VSB) serves attachments from an address that carries no file name.
DOWNLOAD = re.compile(r'/system/_content/download\.jsp$', re.I)
# A document named inside a viewer script, a frame or an embedded object.
FILE_ADDRESS = re.compile(r"""["'=(\s]([^"'\s<>(),;{}]+?\.(?:pdf|docx?|xlsx?|pptx?|csv|txt|md))(?=["'\s<>(),;{}]|$)""", re.I)
GENERIC_LABEL = re.compile(r'^(?:点击|请|右键)?(?:下载|下载附件|附件下载|下载地址|点击下载|查看|详情|下载文件|附件|点此|此处|链接)[：:]?$')
# What a page says when it only presents a document through a viewer: none of it is the article.
VIEWER_NOTICE = re.compile(
    r'如果?您?无法(?:在线)?(?:浏览|查看|打开)|安装后即可(?:在线)?浏览|(?:PDF|Word|文档)\s*阅读器|Adobe\s*Reader|福昕|Foxit|'
    r'WPS\s*Office|下载此|请\s*(?:下载|点击|见|查看)(?:附件|文件|原文)|详见附件|见附件|附件请(?:下载|见|查阅)|请先下载|'
    r'^(?:附件|下载|下载附件|点击下载|附件下载|在线预览|预览|下载文件)[：:]?$|^(?:或|和|及|、|,|，|。|及或)$')


def canonical(url):
    parts = urlsplit(url)
    if (parts.scheme not in ('https', 'http') or not parts.hostname or parts.username is not None
            or parts.port not in (None, 443 if parts.scheme == 'https' else 80)
            or re.search(r'[\\\x00-\x1f%]', parts.netloc) or len(url) > 1800):
        raise ValueError('请使用公开网站的标准 HTTP 或 HTTPS 地址')
    host = parts.hostname.encode('idna').decode().lower()
    if not re.fullmatch('[a-z0-9.-]+', host) or '.' not in host:
        raise ValueError('域名无效')
    path = unquote(parts.path, errors='strict') or '/'
    if re.search(r'[\\%\x00-\x1f;]', path):
        raise ValueError('路径无效')
    clean = '/' + posixpath.normpath(path).lstrip('/')
    if path.endswith('/') and clean != '/':
        clean += '/'
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=32)
             if not k.lower().startswith(('utm_', 'spm', 'fbclid'))]
    if any(k.lower() in ('access_token','token','password','session','sessionid','key','api_key') for k, _ in query):
        raise ValueError('网页链接含有凭据参数')
    result = urlunsplit((parts.scheme, host, quote(clean), urlencode(query), ''))
    if len(result) > 1800:
        raise ValueError('网址过长')
    return result


def directory(url):
    return canonical(url)


def in_scope(url, root):
    base, target = urlsplit(root), urlsplit(url)
    if (base.scheme, base.netloc) != (target.scheme, target.netloc):
        return False
    if base.query or '.' in base.path.rsplit('/', 1)[-1]:
        # A listing endpoint may paginate by query string. Do not widen to the entire host.
        return target.path == base.path
    return target.path == base.path or target.path.startswith(base.path.rstrip('/') + '/')


def resolve(host):
    """The address to connect to, IPv4 preferred. Private and public addresses are both accepted: a
    campus commonly publishes its public sites on private addresses."""
    addresses = [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(
        host, None, type=socket.SOCK_STREAM)]
    if not addresses:
        raise ValueError('域名无法解析')
    return str(min(addresses, key=lambda ip: ip.version))


class AuthenticationRequired(ValueError):
    pass


def download(url, root, *, robots=False, referer='', credentials=None):
    with httpx.Client(trust_env=False, timeout=12) as client:
        host = urlsplit(url).hostname
        address = resolve(host)
        target = httpx.URL(url).copy_with(host=address)
        # Connect to the resolved address, retaining the original TLS and HTTP identity.
        headers = {'Host': host, 'User-Agent': BOT, 'Accept-Encoding': 'identity'}
        if credentials:
            client.cookies.update(credentials(url))
        if referer:
            headers['Referer'] = referer
        with client.stream('GET', target, headers=headers, extensions={'sni_hostname': host}) as response:
            if robots and response.status_code == 404:
                return b'', url
            if not robots and response.status_code == 401:
                raise AuthenticationRequired('网站要求登录，请配置该站点的认证方式')
            if response.is_redirect and not robots:
                destination = urljoin(url, response.headers.get('location', ''))
                if urlsplit(destination).hostname == 'authserver.cufe.edu.cn':
                    raise AuthenticationRequired('该页面需要学校认证，请检查采集地址是否支持')
                url = canonical(urljoin(url, response.headers.get('location', '')))
                if not in_scope(url, root):
                    raise ValueError('重定向超出目录')
                return None, url
            response.raise_for_status()
            html = 'html' in response.headers.get('content-type', '').lower()
            if referer and html and response.url.path.endswith('/login'):
                raise AuthenticationRequired('附件需要登录')
            if referer and html:
                raise ValueError('下载地址返回网页，请检查附件权限')
            if not robots and not referer and not html:
                raise ValueError('仅支持 HTML 网页')
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise ValueError('网站未提供未压缩正文')
            body = bytearray()
            deadline = time.monotonic() + (120 if referer else 25)
            for block in response.iter_bytes():
                body.extend(block)
                if len(body) > (MAX_FILE if referer else MAX_BYTES) or time.monotonic() > deadline:
                    raise ValueError('网页超出读取限制')
            return bytes(body), url


@lru_cache(maxsize=64)
def robots_cache(root, hour):
    body, address = download(urljoin(root, '/robots.txt'), root, robots=True)
    rules = RobotFileParser(address)
    rules.parse(body.decode('utf-8-sig', 'replace').splitlines())
    return rules


def fetch(url, root, *, referer='', credentials=None):
    rules = robots_cache(root, int(time.time() // 3600))
    for _ in range(5):
        if not in_scope(url, root) or not rules.can_fetch(BOT, url):
            raise ValueError('网站限制采集或链接超出目录')
        delay = rules.crawl_delay(BOT) or 1
        if delay > 60:
            raise ValueError('站点要求的访问间隔超过一分钟')
        time.sleep(delay)
        if credentials:
            body, url = download(url, root, referer=referer, credentials=credentials)
        else:
            body, url = download(url, root, referer=referer) if referer else download(url, root)
        if body is not None:
            return body, url
    raise ValueError('重定向次数过多')



def squash(text):
    """Text without any whitespace, for comparisons."""
    return ''.join(str(text).translate(ZERO).split())


def tidy(text):
    """Text without zero-width characters and with runs of whitespace reduced to one space."""
    return ' '.join(str(text).translate(ZERO).split())


def says(text):
    """Whether a piece of text is more than a date, a count or a separator."""
    return not SILENT.fullmatch(text)


def skipped(tag, skip):
    """Whether an element, or an element around it, is in a set of element ids."""
    return id(tag) in skip or any(id(a) in skip for a in tag.parents)


def leading_words(tag):
    """The text an element starts with, up to its first child element."""
    parts = []
    for side in tag.contents:
        if isinstance(side, Tag):
            break
        if isinstance(side, NavigableString) and not isinstance(side, NON_TEXT):
            parts.append(str(side))
    return ''.join(parts)


def nearest(siblings):
    """The first sibling that is an element or says something."""
    for side in siblings:
        if isinstance(side, Tag) or squash(side):
            return side
    return None


def furniture(base):
    """Elements that are page furniture rather than content, as a set of element ids: those named so by
    class or id, hidden boxes, the line of links that says where the page sits, and "下一页：…" items.
    Also returns the last link of that line, if any."""
    found = set()
    for tag in base.find_all(True):
        if tag.name == 'a':
            continue
        named = ' '.join(tag.get('class', [])) + ' ' + (tag.get('id') or '')
        if (FURNITURE.intersection(word.lower() for word in TOKEN.findall(named))
                or HIDDEN.search(tag.get('style') or '')):
            found.add(id(tag))
    last = ''
    for a in base.find_all('a'):
        node = a.parent
        for _ in range(3):
            if node is None or node is base:
                break
            if TRAIL.match(leading_words(node)):
                found.add(id(node))
                last = tidy(a.get_text()) or last
                break
            node = node.parent
        side = nearest(a.previous_siblings)
        label = tidy(side.get_text() if isinstance(side, Tag) else side) if side is not None else ''
        node = a.parent
        if STEP.match(label) and node is not None and node is not base and len(squash(node.get_text())) <= 120:
            found.add(id(node))
    return found, last


def pagers(base, own, link):
    """Short elements that only page through a list ("首页 上页 1 下页 尾页", "共3页 …"), as element ids."""
    found = set()
    for tag in base.find_all(True):
        size = own.get(id(tag), 0) + link.get(id(tag), 0)
        if tag.name != 'a' and 0 < size <= 80 and PAGER.search(squash(tag.get_text())):
            found.add(id(tag))
    return found


def measure(root, skip):
    """Own (non-link) and link text length of every element under root, by element id; skipped elements
    count as empty. Also returns, by element id, the pieces of text directly inside each element."""
    own, link, words, inside, excluded, direct, linked = {}, {}, {}, {}, set(), {}, {}
    inside[id(root)] = False
    for node in root.descendants:
        parent = node.parent
        if isinstance(node, Tag):
            inside[id(node)] = inside[id(parent)] or node.name == 'a'
            if id(node) in skip or id(parent) in excluded:
                excluded.add(id(node))
        elif isinstance(node, NavigableString) and not isinstance(node, NON_TEXT):
            if id(parent) in excluded:
                continue
            text = tidy(node)
            if text:
                if inside[id(parent)]:
                    linked[id(parent)] = linked.get(id(parent), 0) + len(text)
                else:
                    direct[id(parent)] = direct.get(id(parent), 0) + len(text)
                    words.setdefault(id(parent), []).append(text)
    for tag in reversed([node for node in root.descendants if isinstance(node, Tag)]):
        key = id(tag)
        o, l = (0, 0) if key in skip else (direct.get(key, 0), linked.get(key, 0))
        for child in tag.children:
            if isinstance(child, Tag):
                o, l = o + own[id(child)], l + link[id(child)]
        own[key], link[key] = o, l
    children = [c for c in root.children if isinstance(c, Tag)]
    own[id(root)] = direct.get(id(root), 0) + sum(own[id(c)] for c in children)
    link[id(root)] = linked.get(id(root), 0) + sum(link[id(c)] for c in children)
    return own, link, words


def has_body_text(root, words, titled):
    """Find prose in a discarded sibling, ignoring repeated page titles."""
    todo = [root]
    while todo:
        node = todo.pop()
        if id(node) in titled or node.name in (*HEADINGS, "header", "h5", "h6"):
            continue
        if any(says(word) for word in words.get(id(node), ())):
            return True
        todo.extend(child for child in node.children if isinstance(child, Tag))
    return False


def descend(body, own, words, titled):
    """Strip wrappers without dropping shorter blocks of the same article."""
    node = body
    while True:
        children = [c for c in node.children if isinstance(c, Tag) and own[id(c)]]
        best = max(children, key=lambda c: own[id(c)], default=None)
        if best is None or own[id(best)] < 0.6 * max(own[id(node)], 1):
            return node
        if (any(says(word) for word in words.get(id(node), ()))
                or any(has_body_text(c, words, titled) for c in children if c is not best)):
            return node
        node = best


def render(node, skip, without=()):
    """One line per block, nested blocks on their own line, a table row's cells on one line."""
    lines, buf = [], []

    def flush():
        line = tidy(''.join(buf))
        del buf[:]
        if line:
            lines.append(line)

    stack = [(iter(node.children), False)]
    while stack:
        try:
            child = next(stack[-1][0])
        except StopIteration:
            if stack.pop()[1]:
                flush()
            continue
        if id(child) in skip or id(child) in without:
            continue
        if isinstance(child, NavigableString):
            if not isinstance(child, NON_TEXT):
                buf.append(str(child))
        elif child.name == 'br':
            flush()
        elif child.name == 'tr':
            flush()
            cells = [tidy(cell.get_text()) for cell in child.find_all(['td', 'th'])]
            line = ' | '.join(cell for cell in cells if cell)
            if line:
                lines.append(line)
        else:
            block = child.name in BLOCKS
            if block:
                flush()
            stack.append((iter(child.children), block))
    flush()
    return '\n'.join(lines)


def around(box, skip):
    """Headings near the box, nearest first: the one at its top, then those above it at each level
    around it. A heading inside the content names the page only when nothing precedes it there."""
    node, child = box, None
    for _ in range(6):
        for h in node.find_all(HEADINGS):
            if skipped(h, skip) or not squash(h.get_text()):
                continue
            led = after = False
            for part in node.descendants:
                if part is h:
                    break
                if part is child:
                    after = True
                    break
                if isinstance(part, NavigableString) and squash(part) and not skipped(part.parent, skip):
                    led = True
                    break
            if not led and not after:
                yield h
            break
        for sibling in reversed([s for s in node.previous_siblings if isinstance(s, Tag)]):
            found = [h for h in sibling.find_all(HEADINGS) if not skipped(h, skip) and squash(h.get_text())]
            if sibling.name in HEADINGS and not skipped(sibling, skip) and squash(sibling.get_text()):
                found.append(sibling)
            yield from reversed(found)
        if node.parent is None or node.name in ('body', 'html'):
            return
        node, child = node.parent, node


def title_of(soup, box, skip, crumb):
    """What names the page. The heading nearest to the box: the one the content system marks, or another
    at the top of the box or right above it when the page title starts with it, so that "学院简介" is
    preferred over "学院简介-信息学院-中央财经大学信息学院" and the masthead's site name is skipped;
    else the last link of the trail on the same condition; else the title tag."""
    groups = [[tag for tag in soup.select(selector) if squash(tag.get_text())] for selector in TITLES]
    named = next((group for group in groups if group), [])
    page = squash(soup.title.get_text()) if soup.title else ''
    for h in around(box, skip):
        text = squash(h.get_text())
        if any(h is tag for tag in named) or len(text) >= 2 and page.startswith(text):
            return tidy(h.get_text()), h
    if named:
        tag = next((tag for tag in named if not skipped(tag, skip)), named[0])
        return tidy(tag.get_text()), tag
    if len(squash(crumb)) >= 2 and page.startswith(squash(crumb)):
        return tidy(crumb), None
    return (tidy(soup.title.get_text()) if soup.title else ''), None


def repeating(base, title):
    """Headings that only repeat the page title, such as the same heading in the side column, as ids."""
    if not title:
        return set()
    return {id(h) for h in base.find_all(HEADINGS) if len(squash(h.get_text())) >= 2
            and title.startswith(squash(h.get_text()))}


def under(tag, titled):
    return id(tag) in titled or any(id(a) in titled for a in tag.parents)


def small(tag, limit=40):
    """An element and its descendant elements, as long as there are few: a label is short."""
    found = []
    for node in tag.descendants:
        if isinstance(node, Tag):
            found.append(node)
            if len(found) > limit:
                return []
    return [tag, *found]


def label_beside(anchor, box, words, titled):
    """The text of the page's own that sits next to a link: a role above a name, a label before it."""
    node = anchor
    for _ in range(4):
        parent = node.parent
        if parent is None or parent is box:
            return ''
        for side in (nearest(node.previous_siblings), nearest(node.next_siblings)):
            if side is None:
                continue
            if isinstance(side, NavigableString):
                if says(tidy(side)):
                    return tidy(side)
                continue
            tags = small(side)
            if not tags or any(under(tag, titled) for tag in tags):
                continue
            for tag in tags:
                for word in words.get(id(tag), ()):
                    if says(word):
                        return word
        node = parent
    return ''


def issued_of(soup):
    stamp = soup.select_one('meta[property="article:published_time"],meta[name="PubDate"],'
                            'meta[name="publishdate"],time[datetime],.arti_update,.publish-time')
    issued = ''
    if stamp:
        issued = parse_date(stamp.get('content') or stamp.get('datetime') or stamp.get_text())
    if not issued:
        match = re.search(r'(?:发布时间|发布日期|发文日期|时间)\s*[:：]\s*([0-9年月日./-]+)',
                          soup.get_text(' ', strip=True))
        issued = parse_date(match[1]) if match else ''
    return issued or None


def attachment_name(anchor, target):
    path = PurePosixPath(unquote(urlsplit(target).path))
    labels = () if anchor is None else (anchor.get('download'), anchor.get_text(' ', strip=True), anchor.get('title'))
    for label in (*labels, path.name):
        name = tidy(label or '').replace('\\', '/').split('/')[-1]
        if PurePosixPath(name).suffix.lower() in FORMATS and not any(ord(c) < 32 for c in name):
            return name[-180:]
    return ''


def linked_file(anchor, target):
    """The name a linked document is filed under, or ''. The site's download address carries no
    file name, so the link's own words stand in: a link that names the file is filed under that
    name, any other with ``.bin`` until the platform has the bytes and can tell what they are
    (campus_tasks.process). Until 2026-12-19 such a link was taken for a page and failed."""
    if not DOWNLOAD.search(urlsplit(target).path or ''):
        return ''
    name = attachment_name(anchor, target)
    if name:
        return name
    label = tidy(anchor.get_text(' ', strip=True) or anchor.get('title') or '')
    if not label or GENERIC_LABEL.fullmatch(label):
        label = '附件'
    label = re.sub(r'[\\/:*?"<>|\x00-\x1f]', ' ', label).strip()[:120]
    return (label or '附件') + '.bin'


def embedded_files(markup, url, attachments):
    """Documents a viewer script, a frame or an embedded object points to. A page that only shows
    its PDF this way has no link for the crawler to find, yet the document is the page's content."""
    found = []
    for match in FILE_ADDRESS.finditer(markup):
        try:
            target = canonical(urljoin(url, match[1].replace('\\/', '/').replace('&amp;', '&')))
        except ValueError:
            continue
        name = attachment_name(None, target)
        if not name or target == url or not target.startswith(urljoin(url, '/')):
            continue
        if attachments is not None:
            attachments.setdefault(target, name)
        if target not in found:
            found.append(target)
    return found


def presents_only_attachments(text):
    """Whether everything a page says is a viewer's or a download's instruction. The document it
    presents is filed instead; the notice itself is not material (2026-12-17: eight such notices
    were approved into the library as if they were the regulations they pointed at). A page that
    says nothing at all presents nothing: its documents are filed one by one, as before."""
    if not squash(text or ''):
        return False
    for raw in text.splitlines():
        if squash(raw) and not VIEWER_NOTICE.search(tidy(raw)):
            return False
    return True


def extract(body, url, root, *, attachments=None, embedded=None):
    """Links, title, article text and date of a page. ``attachments`` receives the documents it links
    to or embeds (address → name); ``embedded``, if given, the ones a viewer or frame shows."""
    if b'\x00' in body:
        raise ValueError('网页含有二进制数据')
    soup = BeautifulSoup(body, 'html.parser')
    if soup.select_one('input[type="password" i]'):
        raise AuthenticationRequired('网页要求登录，已停止采集认证页面')
    shown = []
    for tag in soup.select('script,style,noscript,template,iframe,svg,object,embed,[hidden],footer,aside'):
        if tag.name in ('script', 'iframe', 'object', 'embed'):
            for target in embedded_files(str(tag), url, attachments):
                if target not in shown:
                    shown.append(target)
        tag.decompose()
    if embedded is not None:
        embedded.extend(shown)
    # A content system wraps an article in its vote or comment form: keep what is inside, drop the controls.
    for tag in soup.select('form'):
        tag.unwrap()
    for tag in soup.select('input,select,textarea,button,label'):
        tag.decompose()
    links = {}
    for a in soup.select('a[href]'):
        try:
            target = canonical(urljoin(url, a['href']))
        except ValueError:
            continue
        name = linked_file(a, target)
        if name:
            if attachments is not None and target != url and target.startswith(urljoin(url, '/')):
                attachments.setdefault(target, name)
            continue
        if (in_scope(target, root) and target != url and
                not re.search(r'\.(jpg|jpeg|gif|png|zip|pdf|docx?|xlsx?|mp4|pptx?)$', urlsplit(target).path, re.I)):
            links[target] = None
    for tag in soup.select('nav'):
        tag.decompose()
    base = soup.body
    if base is None:
        return list(links), '', '', None
    skip, crumb = furniture(base)
    marked = [tag for tag in soup.select(BODY) if not skipped(tag, skip)]
    if marked:
        # Several articles on one page is a blog index, not a page of its own.
        if len(soup.select('article')) > 1 and marked[0].name == 'article':
            return list(links), '', '', None
        box = next((tag for tag in marked if squash(tag.get_text())), marked[0])
        least = MIN_TEXT
    else:
        # No marked body: the main area is the innermost element holding most of the page's own text.
        own, link, words = measure(base, skip)
        more = pagers(base, own, link)
        if more:
            skip |= more
            own, link, words = measure(base, skip)
        titled = repeating(base, squash(soup.title.get_text()) if soup.title else '')
        box = descend(base, own, words, titled)
        plain = sum(len(word) for tag in [box, *box.find_all(True)] for word in words.get(id(tag), ())
                    if says(word) and not under(tag, titled))
        anchors = [a for a in box.select('a') if not skipped(a, skip) and squash(a.get_text())]
        total, linked = own[id(box)] + link[id(box)], link[id(box)]
        # An article is prose, or a short structured page such as roles above names where at least two
        # links have a label of their own. A list or portal page is mostly links and stays a directory,
        # and so does a page with nothing but its title above the links.
        prose = plain >= MIN_TEXT and total >= MIN_TEXT
        structured = not prose and plain >= 6 and 2 * plain >= linked and len(
            {label for a in anchors if (label := label_beside(a, box, words, titled))}) >= 2
        if not (prose or structured) or len(anchors) >= 10 and linked > 2 * plain:
            return list(links), '', '', None
        least = MIN_TEXT if prose else MIN_TEXT // 2
    title, used = title_of(soup, box, skip, crumb)
    text = render(box, skip | repeating(base, squash(title)), without={id(used)} if used is not None else ())
    if not title or len(text) < least:
        return list(links), '', '', None
    return list(links), title[:180], text, issued_of(soup)
