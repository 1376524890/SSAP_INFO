"""Persistent directory traversal and a permission-scoped view of existing work."""
import asyncio
from contextlib import suppress
from datetime import datetime
import re
from hashlib import sha256
import logging
from io import BytesIO
from urllib.parse import urljoin
from fastapi import UploadFile

import httpx
from fastapi import HTTPException
from psycopg import OperationalError
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

import campus.crawler as crawler
import campus.checkpoints as campus_checkpoints
import campus.oa as campus_oa
import campus.files as campus_files
import campus.freshness as campus_freshness
import campus.intake as campus_intake
import campus.material_review as review
import campus.store as campus_store
import campus.analysis as campus_analysis
import campus.unplaced as campus_unplaced
from identity import connect

logger = logging.getLogger(__name__)


class Directory(BaseModel):
    root: str = Field(max_length=1800)
    source_id: str = Field(default='', max_length=64)
    depth: int = Field(default=10, ge=0, le=2147483647)
    page_limit: int = Field(default=5000, ge=0, le=2147483647)
    daily: bool = False
    daily_time: str = Field(default="08:00", pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


ACCESS = """
    EXISTS (SELECT 1 FROM material_review_grants g JOIN ssap_staff a ON a.id=g.account_id
            JOIN campus_sources s ON s.key=j.source_id
            WHERE a.active AND a.id=j.account_id AND s.active
            AND (g.department='' OR g.department=s.department))
"""


def create(db, account, item, origin, *, manual_review=False):
    try:
        root = crawler.directory(item.root.strip())
    except ValueError as exc:
        raise HTTPException(422, '请输入有效的 HTTP 或 HTTPS 网址') from exc
    # Left blank, the information Agent judges the source; the site itself is registered when the
    # teacher's scope holds no source to file the pages under.
    source = item.source_id or campus_intake.site_source(db, account, root)
    if not db.execute("""SELECT 1 FROM campus_sources s JOIN material_review_grants g
        ON g.department='' OR g.department=s.department WHERE s.key=%s AND s.active
        AND s.kind NOT IN ('校园墙','匿名反馈','匿名问卷') AND g.account_id=%s""",
                      (source, account)).fetchone():
        raise HTTPException(403, '请登记或选择有权限的资料来源')
    row = db.execute("""INSERT INTO web_collections(account_id,source_id,root,origin,depth,page_limit,daily,manual_review,daily_time)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s::time) RETURNING id""",
                     (account, source, root, origin, item.depth, item.page_limit, item.daily, manual_review, item.daily_time)).fetchone()
    db.execute('INSERT INTO web_pages(job,url,depth) VALUES (%s,%s,0)', (row[0], root))
    # Pages this collection files are approved without a reviewer when the Agent suggests it, so
    # record what the libraries held before it started (campus_checkpoints.restore).
    if not manual_review:
        campus_checkpoints.create(db, account, f'采集任务 {row[0]} 登记前的知识库', root)
    if campus_oa.supported(root):
        db.execute("UPDATE web_collections SET state='paused',message=%s WHERE id=%s",
                   (campus_oa.WAIT, row[0]))
    return {'id': row[0]}


def enqueue_files(db, job, parent, depth, files, issued=None):
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO web_pages(job,url,depth,attachment_name,title,parent_url,issued)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(job,url) DO NOTHING""",
            [(job, link, depth, name, name, parent, issued) for link, name in files.items()])


def collect_files(db, account, source, origin, url, files):
    """Queue a named page's attachments independently of the parent review."""
    try:
        url = crawler.canonical(url)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    row = db.execute("""INSERT INTO web_collections(account_id,source_id,root,origin,depth,page_limit,
                       daily,single_page,manual_review) VALUES (%s,%s,%s,%s,0,1,false,true,true)
                       ON CONFLICT(account_id,source_id,root) WHERE single_page DO NOTHING RETURNING id""", (account, source, url, origin)).fetchone()
    if row:
        job = row[0]
    else:
        job, state = db.execute("""SELECT id,state FROM web_collections
            WHERE account_id=%s AND source_id=%s AND root=%s AND single_page FOR UPDATE""", (account, source, url)).fetchone()
        if state in ('done', 'partial', 'failed'):
            restart(db, job)
            db.execute('DELETE FROM web_pages WHERE job=%s', (job,))
    enqueue_files(db, job, url, 0, files)
    db.commit()
    return job


def restart(db, job):
    db.execute('''INSERT INTO web_collection_history(job,started,state,pages)
        SELECT j.id,j.started,j.state,jsonb_agg(to_jsonb(p) ORDER BY p.id)
        FROM web_collections j JOIN web_pages p ON p.job=j.id WHERE j.id=%s GROUP BY j.id''', (job,))
    db.execute('DELETE FROM web_pages WHERE job=%s', (job,))
    db.execute('INSERT INTO web_pages(job,url,depth) SELECT id,root,0 FROM web_collections WHERE id=%s', (job,))
    # Every page is read again: what the queue held for the old run is over, and a page that fails
    # again is registered anew (2026-12-21: 1,200 of 1,406 pending items were of pages long since read).
    db.execute("SELECT ssap_unplaced_forget(%s, NULL, 'restart')", (job,))
    db.execute("""UPDATE web_collections SET state='queued',limited=false,started=now(),
               next_run=now(),message='',login_retries=0,login_error='',login_attempt_at=NULL
               WHERE id=%s""", (job,))


def control(db, account, job, action, *, administrator=False):
    row = db.execute(f"""SELECT state,daily FROM web_collections j
        WHERE id=%s AND (%s OR (account_id=%s AND {ACCESS})) FOR UPDATE""", (job, administrator, account)).fetchone()
    if not row:
        raise HTTPException(404, '任务不可用')
    state, daily = row
    if action == 'cancel':
        owner, root = db.execute("SELECT account_id,root FROM web_collections WHERE id=%s", (job,)).fetchone()
        cancel(db, job)
        db.execute("SELECT ssap_unplaced_forget(%s, NULL, 'cancel')", (job,))
        # The school login session belongs to the whole account now: close it only when no other
        # collection task of this account still uses it.
        remaining = db.execute("SELECT 1 FROM web_collections WHERE account_id=%s AND login_at IS NOT NULL",
                               (owner,)).fetchone()
        if not remaining:
            campus_oa.release(dict(account_id=owner, root=root, id=job))
    elif action == 'pause' and state in ('running', 'queued'):
        db.execute("UPDATE web_collections SET state='paused' WHERE id=%s", (job,))
    elif action == 'resume' and state == 'paused':
        db.execute("""UPDATE web_collections SET state='queued',next_run=now(),
                   login_retries=0,login_error='',login_attempt_at=NULL WHERE id=%s""", (job,))
    elif action == 'restart' and state in ('done', 'partial', 'failed'):
        restart(db, job)
    elif action == 'daily':
        db.execute("""UPDATE web_collections SET daily=NOT daily,
                   next_run=CASE WHEN state IN ('done','partial','failed') THEN ssap_next_daily(daily_time)
                   ELSE next_run END WHERE id=%s""", (job,))
    else:
        raise HTTPException(409, '任务状态已变化，请刷新')
    return {'id': job}


def cancel(db, job):
    """Remove only this collection task, its pages and its past runs.
    The review tickets it produced are the teacher's to approve or reject, and stay. A page the task is
    still reading is dropped: its access check no longer finds the task. One that is already being filed
    finishes and keeps its ticket."""
    db.execute('DELETE FROM web_collection_history WHERE job=%s', (job,))
    db.execute('DELETE FROM web_pages WHERE job=%s', (job,))
    db.execute('DELETE FROM web_collections WHERE id=%s', (job,))


# A failure to reach the information workflow at all (not one page the workflow refused): the whole
# task pauses instead of marking every queued page failed. On 2026-12-25 an app container without the
# Dify network burnt 832 pages this way in under an hour.
OUTAGE = ("连接失败", "未配置", "提前关闭", "无法核对工单回执", "工单格式不正确", "返回格式无效")


def service_outage(exc):
    """Whether an HTTPException means the information workflow is unreachable as a whole."""
    detail = exc.detail if isinstance(exc, HTTPException) and isinstance(exc.detail, dict) else {}
    return (isinstance(exc, HTTPException) and exc.status_code == 503
            and detail.get("code") == "service_unreachable"
            and any(mark in str(detail.get("message", "")) for mark in OUTAGE))


def submit_page(db, job, page, url, title, text, issued, *, content=None, filename='', document=''):
    source = job['source_id']
    document = document or 'web-' + sha256(f'{source}\n{url}'.encode()).hexdigest()[:48]
    body = f'{title}\n原文链接：{url}\n发文日期：{issued or "未标明"}\n\n{text}'
    original = None
    if content is not None:
        if len(body) > campus_intake.MAX_TEXT:
            raise ValueError(f'附件正文和来源信息超过 {campus_intake.MAX_TEXT:,} 字符')
        original = (filename or title, content, body)
    digest = sha256(content if content is not None else body.encode()).hexdigest()
    # Keep the existing URL-based document and raw digest for old deployments.
    # This additional fingerprint excludes the traversal path and the URL added by SSAP.
    fingerprint = digest if content is not None else sha256(
        f'page\n{title}\n{issued or ""}\n{text}'.encode()).hexdigest()
    # A file's bytes can change between two reads of the same notice (the OA prints its PDF again)
    # while its text is unchanged. Compare the text, and leave the URL out: an OA attachment's
    # download address carries a login-session token that changes on every collection.
    key = f'file\n{title}\n{issued or ""}\n{text}' if content is not None else f'page\n{title}\n{issued or ""}\n{text}'
    normalized = sha256(campus_freshness.canonical(key).encode()).hexdigest()
    previous = db.execute('SELECT digest,ticket,normalized_hash FROM web_revisions WHERE document=%s', (document,)).fetchone()
    unchanged = bool(previous) and (previous[0] == digest or previous[2] == normalized)
    if previous and not unchanged and previous[1]:
        # Rows written before the text key above stored the file's raw hash here. The ticket holds
        # the text last filed for this address: the same text is an unchanged page, not a duplicate.
        old = db.execute("SELECT material->>'body' FROM material_review_tickets WHERE id=%s", (previous[1],)).fetchone()
        unchanged = bool(old and old[0] and campus_freshness.canonical(old[0]) == campus_freshness.canonical(body))
    if unchanged:
        db.execute('UPDATE web_revisions SET checked=now(),content_hash=%s,normalized_hash=%s WHERE document=%s',
                   (fingerprint, normalized, document))
        return '未变化', previous[1]
    if not previous:
        # A mirror may reuse a current ticket in the SAME registered source. Never
        # redirect edits of an established URL into another document's history.
        mirror = db.execute("""SELECT r.ticket FROM web_revisions r
            JOIN material_review_tickets t ON t.id=r.ticket
            LEFT JOIN campus_versions v ON v.id=t.version_id
            WHERE (r.content_hash=%s OR r.normalized_hash=%s) AND t.source_id=%s
              AND (t.status='pending' OR (t.status='approved' AND v.state IN ('pending','published','archived')))
            ORDER BY r.ticket DESC LIMIT 1""", (fingerprint, normalized, source)).fetchone()
        if mirror:
            return '内容重复', mirror[0]
    # The callback may have committed before the worker persisted web_revisions.
    # Another job may reach the same document first after a restart.
    version = f'web-{page}-{digest[:12]}'
    receipt = db.execute("""SELECT id FROM material_review_tickets WHERE document=%s AND source_id=%s
        AND (version=%s OR (id>%s AND status IN ('pending','approved')
             AND right(version,13)=%s AND material->>'body'=%s))
        ORDER BY id DESC LIMIT 1""",
        (document, source, version, previous[1] if previous else 0, '-' + digest[:12], body.strip())).fetchone()
    if receipt:
        ticket = receipt[0]
    else:
        try:
            result = campus_intake.submit(db, job['account_id'], source_id=source, version=version,
                version_explicit=True, document=document, origin=job['origin'], text=body,
                collected=not job.get('manual_review'), background=True, original=original, url=url if original else None)
            ticket = result['ticket_id']
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            if exc.status_code == 409 and detail.get('code') == 'duplicate_material':
                # The text is already filed under another version or address. A duplicate is skipped
                # like an unchanged page, not counted as a collection failure (2026-12-20).
                found = re.search(r'已有版本\s+(\S+)\s+重复', str(detail.get('message') or ''))
                existing = db.execute("SELECT id FROM material_review_tickets WHERE version=%s ORDER BY id DESC LIMIT 1",
                                      (found[1],)).fetchone() if found else None
                db.execute("""INSERT INTO web_revisions(document,digest,ticket,content_hash,normalized_hash) VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT(document) DO UPDATE SET digest=excluded.digest,ticket=excluded.ticket,
                    content_hash=excluded.content_hash,normalized_hash=excluded.normalized_hash,checked=now()""",
                           (document, digest, existing[0] if existing else None, fingerprint, normalized))
                return '内容重复', existing[0] if existing else None
            if exc.status_code != 504 or not detail.get('ticket_id'):
                raise
            ticket = detail['ticket_id']
    db.execute("""INSERT INTO web_revisions(document,digest,ticket,content_hash,normalized_hash) VALUES (%s,%s,%s,%s,%s)
        ON CONFLICT(document) DO UPDATE SET digest=excluded.digest,ticket=excluded.ticket,
        content_hash=excluded.content_hash,normalized_hash=excluded.normalized_hash,checked=now()""", (document, digest, ticket, fingerprint, normalized))
    return '修订' if previous else '新增', ticket


def file_volumes(db, job, page, url, title, texts, issued, content, filename):
    """A document too long for one material is filed as several, each its own document.

    A whole-semester timetable is one workbook with more text than a material may hold
    (2026-12-22: the OA's 开课课表, refused at 300,000 characters). Its volumes are filed like any
    other collected text — reviewed, indexed and cited one by one — under the file's name with the
    volume number; each has its own document keyed like submit_page's, so a later edition of the
    timetable revises the volumes whose rows changed and leaves the rest alone. The page keeps the
    first volume's ticket. The workbook's bytes are not attached to a volume: they are the whole
    file, and a volume is a part of it (the download address stays in the citation)."""
    source = job['source_id']
    first = None
    for number, part in enumerate(texts, 1):
        document = 'web-' + sha256(f'{source}\n{url}\n第{number}部分'.encode()).hexdigest()[:48]
        name = f'{title}（第 {number} 部分，共 {len(texts)} 部分）'
        _, ticket = submit_page(db, job, page, url, name, part, issued, document=document)
        first = first or ticket
    return f'分档入库 {len(texts)} 部分', first


def refile(db, ticket_ids):
    """Read the pages of tickets whose information run was interrupted once more.

    Such a ticket carries no judgement, so nothing can be suggested for it. The interrupted ticket is
    removed and the page filed again (campus_intake.submit), which gives it what every collected page
    gets: the Agent's judgement and the platform's decision on it. An attachment has no page text to
    file again: its ticket is removed and it is queued on its task, to be read like any other page
    (2026-12-21: 17 教务处 forms had waited since a deploy interrupted their runs).
    """
    outcomes = []
    for ticket_id in ticket_ids:
        with db.cursor(row_factory=dict_row) as cur:
            page = cur.execute(f"""
                SELECT p.id, p.job, p.url, p.title, p.issued, t.material->>'body' AS body, j.manual_review, p.attachment_name, j.account_id, j.source_id, j.origin,
                       {ACCESS} AS allowed
                  FROM material_review_tickets t JOIN web_pages p ON p.ticket=t.id
                  JOIN web_collections j ON j.id=p.job
                 WHERE t.id=%s AND t.status='pending' AND t.relevance=''
            """, (ticket_id,)).fetchone()
        # The page's text as the crawler handed it in: title, link and date, then the body.
        lines = (page["body"] or "").split("\n", 3) if page else []
        reason = None
        if not page:
            reason = "不是待审核、没有判定的采集网页"
        elif not page["allowed"]:
            reason = "采集权限已失效"
        elif page["attachment_name"]:
            review.discard(db, ticket_id)
            db.execute("UPDATE web_pages SET stage='queued',checked=NULL,ticket=NULL WHERE id=%s", (page["id"],))
            db.execute("""UPDATE web_collections SET state='queued',next_run=now(),message=''
                         WHERE id=%s AND state IN ('done','partial','failed')""", (page["job"],))
            db.commit()
            outcomes.append({"id": ticket_id, "ticket": None, "stage": "已重新排队", "reason": None})
            continue
        elif len(lines) != 4 or not lines[1].startswith("原文链接：") or not lines[2].startswith("发文日期："):
            reason = "无法还原网页正文"
        if reason:
            outcomes.append({"id": ticket_id, "ticket": None, "reason": reason})
            continue
        review.discard(db, ticket_id)
        stage, ticket = submit_page(db, page, page["id"], page["url"], lines[0], lines[3], page["issued"])
        db.execute('UPDATE web_pages SET stage=%s,ticket=%s,checked=now() WHERE id=%s', (stage, ticket, page["id"]))
        outcomes.append({"id": ticket_id, "ticket": ticket, "stage": stage, "reason": None})
    return outcomes


def filed_name(filename, content):
    """The name a downloaded document is filed under: the site's download address carries no file
    name, so the link's words stood in until the bytes could say what the document is."""
    try:
        return campus_files.kind_of(filename, content)[1]
    except ValueError as error:
        raise ValueError(str(error)) from None


def fetch_for_job(job, url, root, **options):
    try:
        return crawler.fetch(url, root, **options)
    except crawler.AuthenticationRequired:
        if not campus_oa.school(job["root"]):
            raise
    return crawler.fetch(url, root, credentials=lambda link: campus_oa.access(job, link), **options)


def read_document(job, url, link, name):
    """A page that only presents one document is filed as that document, under the page's own
    address: the material carries the page's title and date, and a later document at the same
    page replaces it as a new version in the usual way."""
    content, _ = fetch_for_job(job, link, urljoin(job['root'], '/'), referer=url)
    name = filed_name(name, content)
    _, _, text = campus_intake.read_upload(UploadFile(BytesIO(content), filename=name), ocr_pages=campus_files.MAX_PAGES)
    text = f'附件：{name}\n附件地址：{link}\n\n{text}'
    return text, content, name


_PRIOR = {}


def _prior_index(db, job):
    """Processed pages of earlier runs of this task (same source and root), newest first.

    Keyed by basic metadata only: URL (or parent + attachment name for OA attachments whose
    download address carries a login-session token), title and issue date. A page whose earlier
    run passed with the same basic metadata is skipped without fetching it again."""
    key = (job['id'], job.get('started'))
    cached = _PRIOR.get(key)
    if cached is not None:
        return cached
    params = (job['source_id'], job['root'], job['id'], job['source_id'], job['root'])
    rows = db.execute("""
        SELECT COALESCE(x.url,''), COALESCE(x.parent_url,''), COALESCE(x.attachment_name,''),
               COALESCE(x.title,''), COALESCE(x.issued,''), x.ticket
        FROM (
            SELECT p.url, p.parent_url, p.attachment_name, p.title, p.issued::text AS issued,
                   p.ticket, p.checked, p.stage
            FROM web_pages p JOIN web_collections j ON j.id=p.job
            WHERE j.source_id=%s AND j.root=%s AND p.job<>%s
            UNION ALL
            SELECT e->>'url', e->>'parent_url', e->>'attachment_name', e->>'title', e->>'issued',
                   nullif(e->>'ticket','')::bigint, (e->>'checked')::timestamptz, coalesce(e->>'stage','')
            FROM web_collection_history h JOIN web_collections j ON j.id=h.job,
                 jsonb_array_elements(h.pages) e
            WHERE j.source_id=%s AND j.root=%s
        ) x JOIN material_review_tickets t ON t.id=x.ticket
        WHERE x.checked IS NOT NULL AND x.stage NOT LIKE '失败%%'
        ORDER BY x.checked DESC""", params).fetchall()
    by_url, by_parent = {}, {}
    for url, parent, attachment, title, issued, ticket in rows:
        by_url.setdefault((url, attachment, title, issued), ticket)
        by_parent.setdefault((parent, attachment, title, issued), ticket)
    # Attachments whose latest earlier run failed: when their unchanged notice is skipped by
    # metadata, they are queued again instead of being silently left out.
    recent = db.execute("""
        SELECT DISTINCT ON (x.parent_url, x.attachment_name)
               COALESCE(x.url,''), COALESCE(x.parent_url,''), COALESCE(x.attachment_name,''),
               COALESCE(x.title,''), COALESCE(x.issued,''), COALESCE(x.depth,0), COALESCE(x.stage,'')
        FROM (
            SELECT p.url, p.parent_url, p.attachment_name, p.title, p.issued::text AS issued,
                   p.depth, p.stage, p.checked
            FROM web_pages p JOIN web_collections j ON j.id=p.job
            WHERE j.source_id=%s AND j.root=%s AND p.job<>%s
            UNION ALL
            SELECT e->>'url', e->>'parent_url', e->>'attachment_name', e->>'title', e->>'issued',
                   (e->>'depth')::int, coalesce(e->>'stage',''), (e->>'checked')::timestamptz
            FROM web_collection_history h JOIN web_collections j ON j.id=h.job,
                 jsonb_array_elements(h.pages) e
            WHERE j.source_id=%s AND j.root=%s
        ) x
        WHERE COALESCE(x.parent_url,'')<>'' AND COALESCE(x.attachment_name,'')<>''
          AND x.checked IS NOT NULL
        ORDER BY x.parent_url, x.attachment_name, x.checked DESC""", params).fetchall()
    failed = {}
    for url, parent, attachment, title, issued, depth, stage in recent:
        if stage.startswith('失败'):
            failed.setdefault(parent, []).append((url, attachment, title or attachment, issued, depth))
    if len(_PRIOR) >= 8:
        _PRIOR.clear()
    _PRIOR[key] = (by_url, by_parent, failed)
    return by_url, by_parent, failed


def prior_ticket(db, job, *, url, title, issued, attachment_name='', parent='', by_parent=False):
    by_url, parent_map, _ = _prior_index(db, job)
    day = issued.isoformat() if hasattr(issued, 'isoformat') else (issued or '')
    key = (parent if by_parent else url, attachment_name, title or '', day)
    return (parent_map if by_parent else by_url).get(key)


def failed_children(db, job, parent_url):
    """Queue rows for attachments whose latest earlier run failed, under an unchanged notice."""
    failed = _prior_index(db, job)[2].get(parent_url, ())
    return [(job['id'], url, depth, attachment, title, parent_url, issued or None)
            for url, attachment, title, issued, depth in failed]


def process(db, job, page, url, depth, filename='', parent='', issued=None, caption=''):
    root = job['root']
    oa = campus_oa.supported(root)
    oa_notice = oa and not filename
    prior = None
    if oa_notice and url != campus_oa.INDEX and caption:
        prior = prior_ticket(db, job, url=url, title=caption, issued=issued)
    elif filename and (oa or caption):
        prior = prior_ticket(db, job, url=url, title=caption or filename, issued=issued,
                             attachment_name=filename, parent=parent, by_parent=oa)
    if prior:
        if oa_notice:
            retries = failed_children(db, job, url)
            if retries:
                with db.cursor() as cur:
                    cur.executemany("""INSERT INTO web_pages(job,url,depth,attachment_name,title,parent_url,issued)
                        VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(job,url) DO NOTHING""", retries)
        db.execute("SELECT ssap_unplaced_forget(%s, %s, 'read')", (job['id'], url))
        db.execute("UPDATE web_pages SET stage='未变化',ticket=%s,checked=now() WHERE id=%s", (prior, page))
        return
    db.execute("UPDATE web_pages SET stage=%s WHERE id=%s", ('下载附件' if filename else '读取网页', page))
    db.commit()
    files, embedded, document = {}, [], None
    oa_files = {}
    volumes = None
    if oa and url == campus_oa.INDEX:
        rows = campus_oa.retrieve(job, url).json()['items']
        links = [campus_oa.DETAIL + row['id'] + campus_oa.SUFFIX for row in rows]
        title, text, final = '学校公告', '', url
    elif oa_notice:
        result = campus_oa.retrieve(job, url)
        content = result.content
        ext = {'text/plain': '.txt', 'application/pdf': '.pdf', 'application/msword': '.doc',
               'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx'}[result.headers['content-type']]
        title = caption or '学校公告-' + campus_oa.notice_id(url)
        filename = filed_name('oa-' + campus_oa.notice_id(url) + ext, content)
        _, _, text = campus_intake.read_upload(UploadFile(BytesIO(content), filename=filename), ocr_pages=campus_files.MAX_PAGES)
        final = url
        if not text.strip():
            raise ValueError('未取得公告正文')
        if not job['single_page']:
            try:
                oa_files = campus_oa.attachments(job, url)
            except ValueError as error:
                logger.warning('公告 %s 附件列表读取失败：%s', campus_oa.notice_id(url), error)
    elif filename:
        if oa:
            content = campus_oa.attachment(job, url, parent)
        else:
            content, _ = fetch_for_job(job, url, urljoin(root, '/'), referer=parent)
        filename, previous = filed_name(filename, content), filename
        # A text longer than one material may hold comes back as several volumes, filed one by one.
        _, _, volumes = campus_intake.read_upload(UploadFile(BytesIO(content), filename=filename),
                                                  ocr_pages=campus_files.MAX_PAGES, volumes=True)
        # A queued file's own name is its title unless a person gave it another one.
        title, final = caption if caption and caption != previous else filename, url
        volumes = [f'来源网页：{parent}\n{text}' for text in (volumes if isinstance(volumes, list) else [volumes])]
        text = volumes[0]
    else:
        body, final = fetch_for_job(job, url, urljoin(root, '/') if job['single_page'] else root)
        try:
            links, title, text, issued = crawler.extract(body, final, root, attachments=files, embedded=embedded)
        except crawler.AuthenticationRequired:
            if not campus_oa.school(root):
                raise
            body, final = crawler.fetch(url, root, credentials=lambda link: campus_oa.access(job, link))
            links, title, text, issued = crawler.extract(body, final, root, attachments=files, embedded=embedded)
    if not db.execute(f'SELECT 1 FROM web_collections j WHERE id=%s AND {ACCESS}', (job['id'],)).fetchone():
        raise HTTPException(403, '采集权限已失效')
    historical = (not job['single_page'] and not filename
                  and campus_freshness.historical(title, issued, campus_store.today(), text))
    # A page that says nothing but a viewer's or a download's instruction is the document it presents
    # (2026-12-17: 「中央财经大学本科专业目录」 is a PDF behind such a page). It is filed here, as
    # itself; the notice alone is not material. Several documents are filed one by one as before.
    only_files = bool(files) and crawler.presents_only_attachments(text)
    if only_files and not job['single_page'] and len(embedded) <= 1 and (embedded or len(files) == 1):
        document = (embedded or list(files))[0]
    if files and not (document is not None and len(files) == 1):
        # Attachments may be standing rules even on an old notice.
        enqueue_files(db, job['id'], final, depth, {link: name for link, name in files.items() if link != document}, issued)
    if oa_files:
        enqueue_files(db, job['id'], final, depth, oa_files, issued)
    if only_files:
        text = ''
    if (not filename and not job['single_page'] and links
            and (job['depth'] == 0 or depth < job['depth'])):
        limit = job['page_limit']
        if limit:
            count = db.execute("SELECT count(*) FROM web_pages WHERE job=%s AND attachment_name=''",
                               (job['id'],)).fetchone()[0]
            room = max(0, limit - count)
            seen = db.execute("SELECT url FROM web_pages WHERE job=%s AND url=ANY(%s)",
                              (job['id'], links)).fetchall()
            known = {row[0] for row in seen}
            links = [link for link in links if link not in known]
            if len(links) > room:
                db.execute('UPDATE web_collections SET limited=true WHERE id=%s', (job['id'],))
            links = links[:room]
        with db.cursor() as cur:
            cur.executemany("""INSERT INTO web_pages(job,url,depth) VALUES (%s,%s,%s)
                            ON CONFLICT(job,url) DO NOTHING""",
                            [(job['id'], link, depth+1) for link in links])
            if oa:
                metadata, skipped, retries = [], [], []
                by_id = {row["id"]: row for row in rows}
                for link in links:
                    row = by_id[campus_oa.notice_id(link)]
                    match = re.search(r'\b\d{4}-\d{2}-\d{2}\b', row['info'])
                    day = match[0] if match else None
                    metadata.append((row['title'], day, job['id'], link))
                    prior = prior_ticket(db, job, url=link, title=row['title'], issued=day) if row['title'] else None
                    if prior:
                        skipped.append((prior, job['id'], link))
                        retries.extend(failed_children(db, job, link))
                cur.executemany("UPDATE web_pages SET title=%s,issued=%s WHERE job=%s AND url=%s", metadata)
                if skipped:
                    cur.executemany("""UPDATE web_pages SET stage='未变化',ticket=%s,checked=now()
                        WHERE job=%s AND url=%s""", skipped)
                if retries:
                    cur.executemany("""INSERT INTO web_pages(job,url,depth,attachment_name,title,parent_url,issued)
                        VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(job,url) DO NOTHING""", retries)
    db.execute("UPDATE web_pages SET attachment_name=%s,title=%s,issued=%s WHERE id=%s",
               ('' if oa_notice else filename, title, issued, page))
    if volumes and len(volumes) > 1 and not historical:
        # A document too long for one material is filed as several volumes (campus_tasks.file_volumes);
        # the analysis queue holds one text, so the volumes are submitted here, in the reader's turn.
        stage, ticket = file_volumes(db, job, page, final, title, volumes, issued, content, filename if oa else '')
        finish_page(db, job, page, url, stage, ticket)
        return
    if not historical and (document is not None or filename or (text and not job['single_page'])):
        original = content if filename else None
        name = filename if oa else ''
        if document is not None:
            text, original, name = read_document(job, final, document, files[document])
        db.execute("""INSERT INTO web_analysis_queue(page,job,final_url,body,content,filename)
                      VALUES (%s,%s,%s,%s,%s,%s)""", (page, job['id'], final, text, original, name))
        db.execute("UPDATE web_pages SET stage='等待分析' WHERE id=%s", (page,))
        return
    stage = '跳过十年前的时效性公告' if historical else (
        f'发现 {len(files)} 份附件' if files else '目录或未识别正文')
    finish_page(db, job, page, url, stage, None)


def analyse_page(db, job, page, url, depth, filename, parent, issued, title):
    final, text, content, name = db.execute("""SELECT final_url,body,content,filename
        FROM web_analysis_queue WHERE page=%s""", (page,)).fetchone()
    db.execute("UPDATE web_pages SET stage='信息整理' WHERE id=%s", (page,))
    db.commit()
    if not db.execute(f'SELECT 1 FROM web_collections j WHERE id=%s AND {ACCESS}', (job['id'],)).fetchone():
        raise HTTPException(403, '采集权限已失效')
    stage, ticket = submit_page(db, job, page, final, title, text, issued, content=content, filename=name)
    finish_page(db, job, page, url, stage, ticket)


def finish_page(db, job, page, url, stage, ticket):
    if not stage.startswith('失败'):
        # The page was read: what the queue held for it is over (a page that fails again is registered anew).
        db.execute("SELECT ssap_unplaced_forget(%s, %s, 'read')", (job['id'], url))
    db.execute('UPDATE web_pages SET stage=%s,ticket=%s,checked=now() WHERE id=%s', (stage, ticket, page))


# One reader and one analyser across all app instances. The queue survives restarts.
# Limit the number of downloaded originals waiting on a slow workflow per collection.
READABLE = """NOT EXISTS (SELECT FROM web_analysis_queue q WHERE q.job=j.id)
    OR ((SELECT count(*) FROM web_analysis_queue q WHERE q.job=j.id)<8
        AND EXISTS (SELECT FROM web_pages p WHERE p.job=j.id AND p.checked IS NULL
                    AND NOT EXISTS (SELECT FROM web_analysis_queue q WHERE q.page=p.id)))"""
ANALYSABLE = "EXISTS (SELECT FROM web_analysis_queue q WHERE q.job=j.id)"


def step(analysis=False):
    with connect() as db:
        lock = 7351129082 if analysis else 7351129081
        if not db.execute('SELECT pg_try_advisory_lock(%s)', (lock,)).fetchone()[0]:
            return False
        with db.cursor(row_factory=dict_row) as cur:
            job = cur.execute(f"""SELECT j.*, {ACCESS} AS allowed FROM web_collections j
                WHERE next_run<=now() AND (state IN ('queued','running') OR
                 (daily AND state IN ('done','partial','failed')))
                AND ({ANALYSABLE if analysis else READABLE}) ORDER BY next_run,id
                LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
        if not job:
            return False
        key = job['id']
        if not job['allowed'] or not campus_intake.configured():
            db.execute("""UPDATE web_collections SET state='paused',message='请检查来源、权限和工作流配置'
                       WHERE id=%s""", (key,))
            return True
        if job['state'] in ('done', 'partial', 'failed'):
            restart(db, key)
        page = db.execute("""SELECT id,url,depth,attachment_name,parent_url,issued,title FROM web_pages p
            WHERE job=%s AND checked IS NULL AND EXISTS (
                SELECT FROM web_analysis_queue q WHERE q.page=p.id) = %s
            ORDER BY depth,id LIMIT 1""", (key, analysis)).fetchone()
        if not page:
            if analysis or db.execute("SELECT 1 FROM web_pages WHERE job=%s AND checked IS NULL LIMIT 1",
                                      (key,)).fetchone():
                return False
            total, errors, articles, historical = db.execute("""SELECT count(*),count(*) FILTER(WHERE stage LIKE '失败%%'),
                count(ticket),count(*) FILTER(WHERE stage='跳过十年前的时效性公告') FROM web_pages WHERE job=%s""", (key,)).fetchone()
            state = 'failed' if errors == total else 'partial' if errors or job['limited'] or not (articles or historical) else 'done'
            note = '达到网页上限' if job['limited'] else f'跳过 {historical} 篇十年前的时效性公告' if historical else '没有取得可审核的正文' if not articles else ''
            db.execute("""UPDATE web_collections SET state=%s,message=%s,next_run=ssap_next_daily(daily_time)
                       WHERE id=%s""", (state, note, key))
            return True
        db.execute("UPDATE web_collections SET state='running',message='' WHERE id=%s", (key,))
        try:
            worker = analyse_page if analysis else process
            worker(db, job, *page)
        except (campus_oa.LoginRequired, campus_oa.DownloadBroken, crawler.AuthenticationRequired) as auth_error:
            db.rollback()
            if campus_oa.supported(job['root']):
                with suppress(httpx.RequestError):
                    campus_oa.release(dict(account_id=job['account_id'], root=job['root'], id=key))
            if not campus_oa.school(job['root']):
                db.execute("UPDATE web_collections SET state='paused',message=%s WHERE id=%s",
                           (str(auth_error), key))
                return True
            # After a login that died (or a download the school answered with a page), wait before
            # trying the school's login again: one account may only try 3 times per 15 minutes, and
            # an immediate retry loop is what the school treats as risky behaviour.
            db.execute("""UPDATE web_collections SET state='paused',message=%s,
                login_retries=GREATEST(login_retries,1),login_attempt_at=now() WHERE id=%s""",
                       (campus_oa.WAIT, key))
            db.execute("UPDATE web_pages SET stage=%s WHERE id=%s", (campus_oa.WAIT, page[0]))
            db.execute("""UPDATE campus_logins SET status='offline', last_checked_at=now(),
                last_error=CASE WHEN enabled AND coalesce(campus_account,'')<>'' AND password IS NOT NULL
                    THEN '学校登录已失效，正在自动重新登录' ELSE '学校登录已失效，请在任务页完成认证' END
                WHERE account_id=%s""", (job['account_id'],))
            return True
        except (ValueError, OSError, httpx.HTTPError, HTTPException, crawler.ParserRejectedMarkup) as exc:
            db.rollback()
            if service_outage(exc):
                # Pause the task and leave the page queued: the next round would fail the same way, and
                # a service that comes back should not have to re-read hundreds of pages.
                db.execute("UPDATE web_collections SET state='paused', message=%s WHERE id=%s",
                           ('资料整理服务不可用，任务已暂停；请检查资料整理服务连接后恢复任务', key))
                if analysis:
                    db.execute("UPDATE web_pages SET stage='等待分析' WHERE id=%s", (page[0],))
                return True
            code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else getattr(exc, 'status_code', '')
            if isinstance(exc, HTTPException):
                reason = {403:'权限已变化', 409:'资料重复或版本冲突', 422:'正文或整理结果不符合要求',
                          503:'资料整理服务不可用'}.get(code, f'整理请求异常 {code}')
                # Why, in the platform's own words: the access log only shows the status code.
                detail = exc.detail.get('message', '') if isinstance(exc.detail, dict) else str(exc.detail or '')
                if detail and code in (409, 422):
                    reason = (reason + '：' + str(detail))[:80]
            elif isinstance(exc, httpx.HTTPStatusError):
                reason = f'网站返回 {code}'
            else:
                reason = str(exc)[:80] if type(exc) is ValueError else '连接网站或解析网页失败'
            db.execute("UPDATE web_pages SET checked=now(),stage=%s WHERE id=%s", ('失败 · '+reason, page[0]))
            # A page or attachment nobody could read is not lost in the task list: it is on the queue.
            campus_unplaced.register(db, origin="collection_failure", filename=str(page[3] or page[6] or "")[:200], job_id=job['id'],
                                     locator=str(page[1] or "")[:200], evidence=f"{page[6] or ''} · {page[1] or ''}",
                                     seen={"url": str(page[1] or "")[:300], "attachment": bool(page[3])},
                                     reason=reason, operator="collection")
        except OperationalError:
            raise
        except Exception:
            db.rollback()
            logger.exception('采集任务 %s 网页 %s 处理异常', key, page[0])
            db.execute("UPDATE web_collections SET state='paused',message='处理异常，请检查服务日志' WHERE id=%s", (key,))
            return True
        if analysis:
            db.execute("DELETE FROM web_analysis_queue WHERE page=%s", (page[0],))
            db.execute("UPDATE web_collections SET next_run=clock_timestamp() WHERE id=%s AND state='running'", (key,))
            return True
        db.execute("""UPDATE web_collections SET next_run=clock_timestamp(), login_retries=0,
            login_error='', login_attempt_at=NULL WHERE id=%s""", (key,))
        db.execute("""UPDATE campus_logins SET status='online', last_error='',
            last_checked_at=now(), last_login_at=coalesce(last_login_at, now()) WHERE account_id=%s""",
                   (job['account_id'],))
        return True


async def run(stopped):
    async with asyncio.TaskGroup() as workers:
        workers.create_task(run_stage(stopped, False))
        workers.create_task(run_stage(stopped, True))


async def run_stage(stopped, analysis):
    while not stopped.is_set():
        try:
            busy = await asyncio.to_thread(step, analysis)
        except OperationalError:
            logger.exception('采集队列数据库连接中断')
            busy = False
        try:
            await asyncio.wait_for(stopped.wait(), timeout=0.2 if busy else 4)
        except TimeoutError:
            continue


def calculate(db, scope, metric, *args, **kwargs):
    with connect() as tracker:
        key = tracker.execute("""INSERT INTO analysis_runs(account_id,department,metric)
            VALUES (%s,%s,%s) RETURNING id""", (scope['account_id'], scope['department'], campus_analysis.METRICS[metric][0])).fetchone()[0]
    try:
        result = campus_analysis.calculate(db, scope, metric, *args, **kwargs)
        db.execute("UPDATE analysis_runs SET state='done', result_id=%s WHERE id=%s", (result['id'], key))
        return result
    except Exception:
        with connect() as tracker:
            tracker.execute("UPDATE analysis_runs SET state='failed' WHERE id=%s", (key,))
        raise


INDEX_DONE_SHOWN = 30   # materials that arrived lately, shown after the ones still waiting


def indexing(db, administrator, account):
    """Every material still on its way into the libraries, and those that arrived within a day, as rows
    of the task centre: 审核通过 → 上传到知识库 → 建立索引 → 可检索, with the reason when it failed and
    when the loop tries again. What is still waiting comes first and the thirty that arrived most
    recently follow, so a night of approvals does not bury the queue. An administrator sees all of them;
    a teacher the tickets within their review scope. A version without an index row is shown only while
    its approval is a day old."""
    with db.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("""
            SELECT v.id, v.title, v.version, v.category, v.state AS version_state, v.document,
                   t.reviewed_at, t.submitted_at, i.ready, i.document_id IS NOT NULL AS uploaded,
                   i.last_error, i.next_attempt, i.requested_by
            FROM campus_versions v
            LEFT JOIN material_review_tickets t ON t.version_id=v.id
            LEFT JOIN campus_dify_index i ON i.version_id=v.id
            WHERE v.state IN ('pending','published','archived')
              AND (i.version_id IS NULL AND t.reviewed_at>=now()-interval '24 hours'
                   OR i.version_id IS NOT NULL AND (NOT i.ready OR t.reviewed_at>=now()-interval '24 hours'))
              AND (%s OR EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%s
                    AND (g.department='' OR (g.department=coalesce(t.material->>'department','')
                         AND (g.position='' OR g.position=coalesce(t.material->>'position',''))))))
            ORDER BY (i.ready IS NOT DISTINCT FROM true), v.id DESC LIMIT 400""", (administrator, account)).fetchall()
    versions, order = {}, []
    for row in rows:
        entry = versions.get(row["id"])
        if entry is None:
            entry = versions[row["id"]] = dict(row, parts=[])
            order.append(row["id"])
        entry["parts"].append({"ready": row["ready"], "uploaded": row["uploaded"], "error": row["last_error"],
                               "next": row["next_attempt"]})
    jobs = []
    for version_id in order:
        entry = versions[version_id]
        waiting = [part for part in entry["parts"] if part["ready"] is not True]
        if not waiting:
            state = "done"
        elif entry["version_state"] == "pending":
            state = "pending"
        elif any(part["error"] for part in waiting):
            state = "failed"
        elif any(part["uploaded"] for part in waiting):
            state = "running"
        else:
            state = "queued"
        retry = min((part["next"] for part in waiting if part["next"]), default=None)
        phase = {"done": "已迁入过期资料库" if entry["version_state"] == "archived" else "知识库可检索",
                 "pending": "到期生效后进入知识库",
                 "running": "知识库正在建立索引",
                 "queued": "等待索引循环上传到知识库",
                 "failed": "将自动重试" + (f"，下次 {retry.astimezone(campus_store.CAMPUS_TIME):%m-%d %H:%M}" if retry else "")
                 }[state]
        if state == "done" and sum(job["state"] == "done" for job in jobs) >= INDEX_DONE_SHOWN:
            continue   # what arrived lately is a footnote; what is still waiting is the list
        jobs.append({"id": version_id, "kind": "索引入库", "title": entry["title"], "state": state,
                     "started": entry["reviewed_at"] or entry["submitted_at"] or datetime.now(campus_store.CAMPUS_TIME),
                     "phase": phase, "message": (next((part["error"] for part in waiting if part["error"]), "") or "")[:300],
                     "category": entry["category"], "version": entry["version"], "document": entry["document"],
                     "requested_by": entry["requested_by"]})
    return jobs


def queue(db, profile, selected=None, detail_limit=100):
    admin = profile.get('role') == 'admin'
    account, department = profile['account_id'], profile['department']
    with db.cursor(row_factory=dict_row) as cur:
        jobs = cur.execute(f"""SELECT j.id,j.account_id,j.root AS title,j.depth,j.page_limit,j.single_page,j.state,j.started,j.daily,to_char(j.daily_time,'HH24:MI') AS daily_time,j.next_run,j.message,
                j.login_retries,j.login_error,
                EXISTS (SELECT 1 FROM campus_logins l WHERE l.account_id=j.account_id AND l.enabled
                    AND coalesce(l.campus_account,'')<>'' AND l.password IS NOT NULL) AS auto_login,
                count(p.id) AS total,count(p.checked) AS completed,
                count(DISTINCT p.ticket) AS articles,
                count(*) FILTER(WHERE p.stage IN ('未变化','内容重复')) AS reused,
                count(*) FILTER(WHERE p.stage='新增') AS added,
                count(*) FILTER(WHERE p.stage='修订') AS revised,count(*) FILTER(WHERE p.stage LIKE '失败%%') AS errors,
                string_agg(DISTINCT p.stage, ' · ') FILTER(WHERE p.checked IS NULL AND p.stage NOT IN ('queued','等待分析')) AS phase
            FROM web_collections j LEFT JOIN web_pages p ON p.job=j.id
            WHERE %s OR (j.account_id=%s AND {ACCESS}) GROUP BY j.id ORDER BY j.started DESC""", (admin,account)).fetchall()
        for job in jobs:
            job['kind'] = '信息采集'
            job['auth_required'] = job.pop('account_id') == account and job['state'] == 'paused' and job['message'] == campus_oa.WAIT
        details = []
        history = []
        if selected in {job['id'] for job in jobs}:
            history = cur.execute('''SELECT started,state,jsonb_array_length(pages) AS total
                FROM web_collection_history WHERE job=%s ORDER BY started DESC LIMIT 10''', (selected,)).fetchall()
            details = cur.execute("""WITH selected_pages AS MATERIALIZED (
                    SELECT id,url,title,parent_url,issued,stage,checked,ticket,
                        CASE WHEN checked IS NOT NULL THEN 2
                             WHEN stage IN ('queued','等待分析') THEN 1 ELSE 0 END AS priority
                    FROM web_pages WHERE job=%s ORDER BY priority,id LIMIT %s
                ) SELECT p.id,p.url,p.title,p.parent_url,p.issued,p.stage,p.checked,
                    t.id AS ticket,t.status,t.extraction_ok,t.auto_approved,v.state,v.effective_on,v.expires_on,
                    (SELECT bool_or(i.ready) FROM campus_dify_index i WHERE i.version_id=v.id) AS indexed,
                    (SELECT bool_or(i.last_error IS NOT NULL AND NOT i.ready)
                     FROM campus_dify_index i WHERE i.version_id=v.id) AS index_error
                FROM selected_pages p LEFT JOIN material_review_tickets t ON t.id=p.ticket
                  AND EXISTS (SELECT 1 FROM material_review_grants g WHERE g.account_id=%s AND
                    (g.department='' OR (g.department=t.material->>'department'
                     AND (g.position='' OR g.position=t.material->>'position'))))
                LEFT JOIN campus_versions v ON v.id=t.version_id ORDER BY p.priority,p.id""",
                                  (selected, detail_limit, account)).fetchall()
        if admin:
            jobs.extend(cur.execute("""SELECT id,operation,trigger_kind,state,started,finished,total,completed,
                archived,removed,requeued,run_id,message,
                CASE operation WHEN 'archive' THEN '知识归档' WHEN 'cleanup' THEN '过期清理'
                    ELSE '归档与清理' END AS kind,
                CASE operation WHEN 'archive' THEN '归档到期与陈旧资料' WHEN 'cleanup' THEN '清理超期档案与残留索引'
                    ELSE '知识库定期检查与维护' END AS title
                FROM knowledge_runs ORDER BY started DESC LIMIT 100""").fetchall())
        if admin or (profile.get('insights') and department and not profile.get('collections_only')):
            jobs.extend(cur.execute("""SELECT a.id,'数据分析' AS kind,coalesce(r.result->>'label',a.metric) AS title,
                a.started,CASE WHEN a.state='running' AND a.started<now()-interval '10 minutes'
                THEN 'interrupted' ELSE a.state END AS state,a.result_id
                FROM analysis_runs a LEFT JOIN campus_analysis_results r ON r.id=a.result_id
                WHERE %s OR (a.account_id=%s AND a.department=%s) ORDER BY a.started DESC LIMIT 100""",
                                    (admin, account, department)).fetchall())
            jobs.extend(cur.execute("""SELECT id,'态势研判' AS kind,scope,board,run_id,observed_at AS started,
                scope||' · '||CASE board WHEN 'today' THEN '校友圈今日榜' ELSE '校友圈本周榜' END AS title,
                CASE WHEN status='failed' OR failed THEN 'failed' WHEN status='partial' THEN 'partial'
                     WHEN published_at IS NOT NULL THEN 'done' WHEN index_timed_out_at IS NOT NULL THEN 'timeout'
                     WHEN analysis_error IS NOT NULL THEN 'retry' ELSE 'running' END AS state,
                CASE WHEN status<>'complete' THEN '采集不完整' WHEN published_at IS NOT NULL THEN '已发布'
                     WHEN analysis_error IS NOT NULL THEN analysis_error->>'phase'
                     WHEN info IS NULL THEN '议题识别与归类'
                     WHEN index_admitted_at IS NULL THEN '等待知识库索引' ELSE '证据分析与报告生成' END AS phase,
                jsonb_array_length(coalesce(raw_entries,entries)) AS total,
                CASE WHEN published_at IS NOT NULL THEN jsonb_array_length(coalesce(raw_entries,entries))
                     WHEN info IS NULL THEN jsonb_array_length(coalesce(semantic_state->'tags','[]'))
                     ELSE coalesce((semantic_state->>'analyzed')::int,0) END AS completed,
                attempts,status AS collection_status
                FROM campus_wall_observations WHERE %s OR scope IN ('全校',%s) ORDER BY observed_at DESC LIMIT 100""",
                                    (admin, department)).fetchall())
        # Materials on their way into the libraries, for whoever may see the tickets.
        jobs.extend(indexing(db, admin, account))
    priority = {'running': 3, 'queued': 2, 'pending': 2, 'paused': 1, 'failed': 1, 'interrupted': 1}
    jobs.sort(key=lambda job: (priority.get(job['state'], 0), job['started']), reverse=True)
    return {'items': jobs, 'pages': details, 'history': history,
            'today': campus_store.today()}
