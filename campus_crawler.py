"""Read public HTML inside one explicitly selected directory."""
from functools import lru_cache
import ipaddress
import posixpath
import re
import socket
import time
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote, quote, parse_qsl, urlencode
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup, ParserRejectedMarkup
from campus_version_payload import parse_date

BOT = "SSAPCollector"
MAX_BYTES = 4 * 1024 * 1024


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
    root = canonical(url)
    if urlsplit(root).query:
        raise ValueError('根目录不能包含查询参数')
    if re.search(r'\.(s?html?|aspx?|php|jsp)$', root, re.I):
        raise ValueError('请填写栏目目录地址，去掉末尾的网页文件名')
    return root.rstrip('/') + '/'


def public_ip(host):
    addresses = [ipaddress.ip_address(item[4][0]) for item in socket.getaddrinfo(
        host, None, type=socket.SOCK_STREAM)]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or getattr(ip, 'ipv4_mapped', None) or ip in ipaddress.ip_network('64:ff9b::/96')
                            for ip in addresses):
        raise ValueError('仅允许访问公网地址')
    return str(min(addresses, key=lambda ip: ip.version))


def download(url, root, *, robots=False):
    with httpx.Client(trust_env=False, timeout=12) as client:
        host = urlsplit(url).hostname
        address = public_ip(host)
        target = httpx.URL(url).copy_with(host=address)
        # Connect to the verified address, retaining the original TLS and HTTP identity.
        with client.stream('GET', target, headers={'Host': host, 'User-Agent': BOT,
                          'Accept-Encoding': 'identity'}, extensions={'sni_hostname': host}) as response:
            if robots and response.status_code == 404:
                return b'', url
            if response.is_redirect and not robots:
                url = canonical(urljoin(url, response.headers.get('location', '')))
                if not url.startswith(root):
                    raise ValueError('重定向超出目录')
                return None, url
            response.raise_for_status()
            if not robots and 'html' not in response.headers.get('content-type', '').lower():
                raise ValueError('仅支持 HTML 网页')
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise ValueError('网站未提供未压缩正文')
            body = bytearray()
            deadline = time.monotonic() + 25
            for block in response.iter_bytes():
                body.extend(block)
                if len(body) > MAX_BYTES or time.monotonic() > deadline:
                    raise ValueError('网页超出读取限制')
            return bytes(body), url


@lru_cache(maxsize=64)
def robots_cache(root, hour):
    body, address = download(urljoin(root, '/robots.txt'), root, robots=True)
    rules = RobotFileParser(address)
    rules.parse(body.decode('utf-8-sig', 'replace').splitlines())
    return rules


def fetch(url, root):
    rules = robots_cache(root, int(time.time() // 3600))
    for _ in range(5):
        if not url.startswith(root) or not rules.can_fetch(BOT, url):
            raise ValueError('网站限制采集或链接超出目录')
        delay = rules.crawl_delay(BOT) or 1
        if delay > 60:
            raise ValueError('站点要求的访问间隔超过一分钟')
        time.sleep(delay)
        body, url = download(url, root)
        if body is not None:
            return body, url
    raise ValueError('重定向次数过多')


def extract(body, url, root):
    if b'\x00' in body:
        raise ValueError('网页含有二进制数据')
    soup = BeautifulSoup(body, 'html.parser')
    for tag in soup.select('script,style,form,footer,aside,noscript,template,[hidden]'):
        tag.decompose()
    links = {}
    for a in soup.select('a[href]'):
        try:
            target = canonical(urljoin(url, a['href']))
        except ValueError:
            continue
        if (target.startswith(root) and target != url and
                not re.search(r'\.(jpg|jpeg|gif|png|zip|pdf|docx?|xlsx?|mp4|pptx?)$', urlsplit(target).path, re.I)):
            links[target] = None
    for tag in soup.select('nav'):
        tag.decompose()
    article = soup.select_one('article, .v_news_content, .wp_articlecontent, #vsb_content, '
                              '.article-content, .TRS_Editor, #zoom, [itemprop="articleBody"]')
    heading = (soup.select_one('.arti_title, .article-title, .news_title, h2.title, article h1')
               or soup.select_one('h1') or soup.title)
    stamp = soup.select_one('meta[property="article:published_time"],meta[name="PubDate"],'
                            'meta[name="publishdate"],time[datetime],.arti_update,.publish-time')
    issued = ''
    if stamp:
        issued = parse_date(stamp.get('content') or stamp.get('datetime') or stamp.get_text())
    if not issued:
        match = re.search(r'(?:发布时间|发布日期|发文日期|时间)\s*[:：]\s*([0-9年月日./-]+)',
                          soup.get_text(' ', strip=True))
        issued = parse_date(match[1]) if match else ''
    if not article:
        article = soup.select_one('main, .content, #content') or soup.body
        if not article or not article.select_one('p') or len(article.select('a')) > len(article.select('p')):
            return list(links), '', '', None
    if len(soup.select('article')) > 1 and article.name == 'article':
        return list(links), '', '', None
    title = heading.get_text(' ', strip=True) if heading else ''
    text = '\n'.join(' '.join(line.split()) for line in article.get_text('\n', strip=True).splitlines() if line.strip())
    if not title or len(text) < 30:
        return list(links), '', '', None
    return list(links), title[:180], text, issued or None
