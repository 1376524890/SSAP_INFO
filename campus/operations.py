"""Import authorized campus records, review versions, and configure account scope."""
import argparse
from datetime import date
import json
import sys
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, HttpUrl, model_validator
from psycopg.types.json import Jsonb

import campus.dify as campus_dify
from campus.insights import reports
from campus.store import TOPICS, today
from campus.files import MAX_BATCH, MAX_FILE, MAX_TEXT, extract
from pathlib import Path
from identity import connect

Role = Literal["student", "teacher"]
SourceKind = Literal["学校政策", "部门新闻", "官方数据", "人工补充", "校园墙", "匿名反馈", "匿名问卷"]


class Source(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    name: str = Field(min_length=1, max_length=120)
    kind: SourceKind
    owner: str = Field(min_length=1, max_length=120)
    homepage: HttpUrl
    department: str
    cadence: str = Field(min_length=1, max_length=120)


class Material(BaseModel):
    document: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    source: str
    version: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=180)
    category: Literal["政策", "办事指引", "活动", "就业实习", "工作资料", "官方入口", "新闻", "学工数据", "通用知识", "学生信息", "校园热点"]
    keywords: list[str] = Field(min_length=1, max_length=20)
    publisher: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    department: str
    audience_roles: list[Role] = Field(min_length=1, max_length=2)
    position: str = ""
    original_url: HttpUrl | None = None
    official_url: HttpUrl | None = None
    body: str = Field(min_length=1, max_length=MAX_TEXT)
    effective_on: date
    expires_on: date | None = None
    activity_at: AwareDatetime | None = None
    activity_end_at: AwareDatetime | None = None
    location: str | None = None
    # Retrieval enrichment proposed by the information Agent and approved by the
    # reviewer. Empty on legacy rows; indexed text and search recall use it.
    search_summary: str = Field(default="", max_length=400)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    entities: list[dict] = Field(default_factory=list, max_length=40)
    extraction_confidence: str = Field(default="", pattern=r"^(high|medium|low)?$")

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        if self.position and self.audience_roles != ["teacher"]:
            raise ValueError("岗位限阅资料只允许教师访问")
        if self.category in ("工作资料", "学生信息", "校园热点") and self.audience_roles != ["teacher"]:
            raise ValueError(f"{self.category}只允许教师访问")
        if not all(2 <= len(word.strip()) <= 80 for word in self.keywords):
            raise ValueError("检索关键词需要 2 至 80 个字符")
        self.keywords = sorted({word.strip() for word in self.keywords})
        self.aliases = sorted({word.strip() for word in self.aliases if 2 <= len(word.strip()) <= 80})
        return self


class Event(BaseModel):
    external_id: UUID
    topic: str
    day: date
    unanswered: bool = False


class EventImport(BaseModel):
    department: str = Field(min_length=1)
    source: str
    events: list[Event] = Field(max_length=10000)


def audit(db, action, target, operator):
    db.execute("INSERT INTO campus_audit(action, target, operator) VALUES (%s, %s, %s)",
               (action, target, operator))


def register(db, data):
    values = data.model_dump(mode="json")
    db.execute("""
        INSERT INTO campus_sources(key, name, kind, owner, homepage, department, cadence)
        VALUES (%(key)s, %(name)s, %(kind)s, %(owner)s, %(homepage)s, %(department)s, %(cadence)s)
    """, values)


def stage(db, data, *, review=False):
    invalid = ValueError if review else SystemExit
    source = db.execute("SELECT kind, active FROM campus_sources WHERE key = %s FOR SHARE",
                        (data.source,)).fetchone()
    if not source or not source[1] or source[0] in ("校园墙", "匿名问卷", "匿名反馈"):
        raise invalid("请使用有效的正式资料来源；匿名信号使用 import-events。")
    db.execute("INSERT INTO campus_documents(key, source) VALUES (%s, %s) ON CONFLICT DO NOTHING",
               (data.document, data.source))
    owner = db.execute("SELECT source FROM campus_documents WHERE key = %s FOR UPDATE",
                       (data.document,)).fetchone()[0]
    if owner != data.source:
        raise invalid("资料编号已归属另一来源。")
    values = data.model_dump()
    values["original_url"] = str(data.original_url) if data.original_url else ""
    values["official_url"] = str(data.official_url) if data.official_url else None
    # Compare the plain list with what PostgreSQL returns; wrap as Jsonb only for the INSERT.
    entities = values["entities"]
    existing = db.execute("""
        SELECT title, category, keywords, publisher, audience, department, audience_roles, position,
               original_url, official_url, body, effective_on, expires_on, activity_at, activity_end_at, location,
               search_summary, aliases, entities, extraction_confidence
        FROM campus_versions WHERE document = %s AND version = %s
    """, (data.document, data.version)).fetchone()
    fields = ("title", "category", "keywords", "publisher", "audience", "department", "audience_roles",
              "position", "original_url", "official_url", "body", "effective_on", "expires_on",
              "activity_at", "activity_end_at", "location", "search_summary", "aliases", "entities",
              "extraction_confidence")
    if existing:
        if existing != tuple(values[field] for field in fields):
            raise invalid("同一版本的内容已变化，请使用新版本编号。")
        return False
    values["entities"] = Jsonb(entities)
    db.execute("""
        INSERT INTO campus_versions(document, version, title, category, keywords, publisher, audience,
            department, audience_roles, position, original_url, official_url, body, effective_on,
            expires_on, activity_at, activity_end_at, location, search_summary, aliases, entities,
            extraction_confidence)
        VALUES (%(document)s, %(version)s, %(title)s, %(category)s, %(keywords)s, %(publisher)s, %(audience)s,
            %(department)s, %(audience_roles)s, %(position)s, %(original_url)s, %(official_url)s,
            %(body)s, %(effective_on)s, %(expires_on)s, %(activity_at)s, %(activity_end_at)s, %(location)s,
            %(search_summary)s, %(aliases)s, %(entities)s, %(extraction_confidence)s)
    """, values)
    return True


def import_files(db, manifest, operator):
    root = manifest.parent.resolve()
    if manifest.stat().st_size > 512 * 1024:
        raise ValueError("导入清单超过 512 KiB")
    entries = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if not isinstance(entries, list) or not 1 <= len(entries) <= 30:
        raise ValueError("清单须为含 1 至 30 个文件的 JSON 数组")
    total = 0
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str) or "body" in entry:
            raise ValueError("每条记录须提供 file 和资料元数据；正文从文件提取")
        path = (root / entry["file"]).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("只能导入清单目录中的常规文件")
        try:
            with path.open("rb") as reader:
                content = reader.read(MAX_FILE + 1)
            total += len(content)
            if total > MAX_BATCH:
                raise ValueError("整批文件超过 64 MiB")
            metadata = {key: value for key, value in entry.items() if key != "file"}
            material = Material.model_validate(dict(metadata, body=extract(path.name, content)))
        except Exception as error:
            # 不回显资料正文或私有路径。
            detail = str(error) if type(error) is ValueError else type(error).__name__
            raise SystemExit(f"{path.name}：导入失败（{detail}）") from None
        created = stage(db, material)
        version = db.execute(
            "SELECT id, state FROM campus_versions WHERE document=%s AND version=%s",
            (material.document, material.version),
        ).fetchone()
        prior = db.execute("SELECT filename, content FROM campus_attachments WHERE version_id=%s",
                           (version[0],)).fetchone()
        if prior and prior != (path.name, content):
            raise SystemExit("同一版本的原始文件不同，请使用新版本编号。")
        if not prior:
            if version[1] != "pending":
                raise SystemExit("只能给待审版本添加文件；请创建新版本。")
            db.execute("INSERT INTO campus_attachments(version_id, filename, content) VALUES (%s,%s,%s)",
                       (version[0], path.name, content))
        if created or not prior:
            audit(db, "import-files", f"{material.document}:{material.version}", operator)
    return len(entries)


def activate_version(db, document, version_id):
    day = today()
    target = db.execute("""
        SELECT 1 FROM campus_versions WHERE id=%s AND document=%s AND state IN ('pending','superseded')
          AND effective_on<=%s AND (expires_on IS NULL OR expires_on>=%s) FOR UPDATE
    """, (version_id, document, day, day)).fetchone()
    if not target:
        return False
    db.execute("""
        UPDATE campus_versions SET state='superseded', superseded_on=%s, superseded_by=%s
        WHERE document=%s AND state='published'
    """, (day, version_id, document))
    db.execute("""
        UPDATE campus_versions SET state='published', superseded_on=NULL, superseded_by=NULL WHERE id=%s
    """, (version_id,))
    return True


def cancel_publication(db, document):
    return db.execute("""
        UPDATE campus_dify_index i SET requested_by = NULL, next_attempt = now()
        FROM campus_versions v
        WHERE i.version_id = v.id AND v.document = %s AND i.requested_by IS NOT NULL
    """, (document,)).rowcount


def publish(db, document, version, operator):
    source = db.execute("""
        SELECT s.active FROM campus_documents d JOIN campus_sources s ON s.key = d.source
        WHERE d.key = %s FOR UPDATE OF d FOR SHARE OF s
    """, (document,)).fetchone()
    if not source or not source[0]:
        raise SystemExit("资料或来源无效。")
    row = db.execute("""
        SELECT id, state, effective_on, expires_on, category
        FROM campus_versions WHERE document = %s AND version = %s
    """, (document, version)).fetchone()
    day = today()
    if (not row or row[1] not in ("pending", "superseded") or row[2] > day
            or (row[3] and row[3] < day)):
        raise SystemExit("只可发布当前有效的待审或上一已审版本。")
    version_id, _, _, _, category = row
    knowledge = campus_dify.configuration()
    if db.execute("SELECT 1 FROM material_review_tickets WHERE version_id=%s", (version_id,)).fetchone():
        raise SystemExit("此资料由教师工单发布，请在工作资料库查看同步状态。")
    if knowledge and knowledge.manages(category):
        queue_index(db, knowledge.dataset_for(category), version_id, document, version, operator)
        return False
    cancel_publication(db, document)
    activate_version(db, document, version_id)
    audit(db, "publish", f"{document}:{version}", operator)
    return True


def queue_index(db, dataset_id, version_id, document, version, operator, *, cancel_others=True):
    if cancel_others:
        cancel_publication(db, document)
    db.execute("""
        INSERT INTO campus_dify_index(dataset_id, version_id, requested_by)
        VALUES (%s, %s, %s)
        ON CONFLICT (dataset_id, version_id) DO UPDATE
        SET requested_by = EXCLUDED.requested_by, next_attempt = now(), last_error = NULL
    """, (dataset_id, version_id, operator))
    audit(db, "publish-request", f"{document}:{version}", operator)


def register_events(db, data):
    row = db.execute("SELECT kind, department, active FROM campus_sources WHERE key = %s FOR SHARE",
                     (data.source,)).fetchone()
    if (not row or row[0] not in ("校园墙", "匿名反馈", "匿名问卷", "官方数据")
            or row[1] not in ("", data.department) or not row[2]):
        raise SystemExit("请使用已登记且获准用于该院系研判的来源。")
    if any(event.topic not in {*TOPICS, "其他议题"} or event.day > today() for event in data.events):
        raise SystemExit("有未登记主题或未来日期。")
    for event in data.events:
        db.execute("""
            INSERT INTO campus_events(department, source, external_id, topic, event_day, unanswered)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
        """, (data.department, data.source, event.external_id, event.topic, event.day, event.unanswered))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator", required=True, help="执行人的校内审计标识")
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("register-source", "stage", "import-events", "weekly", "dify-status"):
        command = commands.add_parser(action)
        if action == "weekly":
            command.add_argument("department")
    for action in ("review", "publish", "withdraw"):
        command = commands.add_parser(action)
        command.add_argument("document")
        if action == "publish":
            command.add_argument("version")
    importer = commands.add_parser("import-files")
    importer.add_argument("manifest", type=Path)
    disable = commands.add_parser("disable-source")
    disable.add_argument("key")
    grant = commands.add_parser("grant")
    grant.add_argument("account")
    grant.add_argument("department")
    grant.add_argument("--position", default="")
    grant.add_argument("--insights", action="store_true")
    for action in ("grant-material-review", "revoke-material-review"):
        permission = commands.add_parser(action)
        permission.add_argument("account")
        permission.add_argument("--department", default="")
        permission.add_argument("--position", default="")
    args = parser.parse_args()
    with connect() as db:
        if args.action == "register-source":
            data = Source.model_validate_json(sys.stdin.read())
            register(db, data)
            target = data.key
        elif args.action == "import-files":
            try:
                count = import_files(db, args.manifest, args.operator)
            except (ValueError, OSError) as error:
                raise SystemExit(f"导入清单无效：{error}") from None
            print(f"已检查 {count} 份文件；新版本待审核发布。")
            return
        elif args.action == "stage":
            data = Material.model_validate_json(sys.stdin.read())
            if not data.original_url:
                raise SystemExit("文本登记需提供原文链接；本地文件请用 import-files。")
            if not stage(db, data):
                print("该版本已登记，内容相同。")
                return
            target = f"{data.document}:{data.version}"
        elif args.action == "review":
            rows = db.execute("""
                SELECT to_jsonb(v) FROM campus_versions v WHERE document = %s ORDER BY id DESC
            """, (args.document,)).fetchall()
            print(json.dumps([row[0] for row in rows], ensure_ascii=False, indent=2))
            return
        elif args.action == "publish":
            published = publish(db, args.document, args.version, args.operator)
            print("资料已发布。" if published else "已登记发布请求，等待 Dify 索引验证。")
            return
        elif args.action == "withdraw":
            db.execute("SELECT 1 FROM campus_documents WHERE key = %s FOR UPDATE", (args.document,))
            changed = db.execute("""
                UPDATE campus_versions SET state = 'withdrawn' WHERE document = %s AND state = 'published'
            """, (args.document,)).rowcount
            cancelled = cancel_publication(db, args.document)
            if not changed and not cancelled:
                raise SystemExit("没有可撤回的发布版本或待处理的发布请求。")
            db.execute("""
                UPDATE campus_dify_index SET next_attempt = now()
                WHERE version_id IN (SELECT id FROM campus_versions WHERE document = %s)
            """, (args.document,))
            target = args.document
        elif args.action == "disable-source":
            changed = db.execute("UPDATE campus_sources SET active = false WHERE key = %s AND active",
                                 (args.key,)).rowcount
            if not changed:
                raise SystemExit("没有可停用的来源。")
            db.execute("""
                UPDATE campus_dify_index i SET next_attempt = now()
                FROM campus_versions v JOIN campus_documents d ON d.key = v.document
                WHERE i.version_id = v.id AND d.source = %s
            """, (args.key,))
            target = args.key
        elif args.action == "dify-status":
            rows = db.execute("""
                SELECT v.document, v.version, v.state, i.dataset_id, i.ready,
                       i.requested_by, i.next_attempt, i.last_error
                FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id
                ORDER BY i.requested_by IS NULL, v.document, v.id DESC
            """)
            columns = [column.name for column in rows.description]
            print(json.dumps([dict(zip(columns, row)) for row in rows], ensure_ascii=False, default=str))
            return
        elif args.action == "import-events":
            data = EventImport.model_validate_json(sys.stdin.read())
            register_events(db, data)
            target = data.source
        elif args.action == "weekly":
            print(json.dumps(reports(db, args.department), ensure_ascii=False, default=str))
            return
        elif args.action in ("grant-material-review", "revoke-material-review"):
            account = db.execute("""
                SELECT a.id FROM accounts a WHERE a.login=%s AND (a.role='teacher' OR EXISTS (
                    SELECT 1 FROM identity_spaces m WHERE m.account_id=a.id AND m.role='teacher'
                )) FOR UPDATE OF a
            """, (args.account,)).fetchone()
            if not account or (args.position and not args.department):
                raise SystemExit("需要教师账号，岗位授权必须指定院系。")
            values = (account[0], args.department, args.position)
            if args.action == "grant-material-review":
                db.execute("INSERT INTO material_review_grants VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", values)
            else:
                db.execute("DELETE FROM material_review_grants WHERE (account_id,department,position)=(%s,%s,%s)", values)
            target = f"{args.account}:{args.department or '全校'}:{args.position}"
        else:
            account = db.execute("SELECT id, role FROM accounts WHERE login = %s FOR UPDATE",
                                 (args.account,)).fetchone()
            if not account or (account[1] != "teacher" and (args.position or args.insights)):
                raise SystemExit("账号不存在，或账号角色不允许岗位与研判授权。")
            db.execute("""
                INSERT INTO campus_access(account_id, department, position, insights) VALUES (%s, %s, %s, %s)
                ON CONFLICT (account_id) DO UPDATE SET department = EXCLUDED.department,
                    position = EXCLUDED.position, insights = EXCLUDED.insights
            """, (account[0], args.department, args.position, args.insights))
            db.execute("DELETE FROM sessions WHERE account_id = %s", (account[0],))
            target = args.account
        audit(db, args.action, target, args.operator)
        print(f"{args.action} {target}")


if __name__ == "__main__":
    main()
