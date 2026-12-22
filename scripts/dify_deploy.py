"""Provision the full 智绘学工 Dify deployment (datasets, skills, agents, apps, tools) declaratively.

Reads ``dify/deploy/manifest.yml`` and makes a real Dify 1.20.0 workspace match it:
datasets → skills → workflow tools (apps + registration) → roster agents (prompt,
skills, tool bindings) → chatflows / workflows → API keys → platform env. Every
resource is found, created or updated by logical key; the real workspace ids live
only in the private state file next to ``--config``. Re-running is idempotent:
unchanged resources are reused, changed ones updated, externally edited drafts
refused. Nothing workspace-specific (dataset ids, agent ids, tool provider ids)
is read from the repository.
"""
import argparse
from base64 import b64encode
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from http.cookiejar import CookieJar
from io import BytesIO
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dify" / "apps"))
from build_graphs import (  # noqa: E402
    INFO_AGENT_PROMPT, INSIGHTS_AGENT_PROMPT, STAFF_AGENT_PROMPT, SUGGESTIONS_AGENT_PROMPT, STUDENT_AGENT_PROMPT,
    agent_soul,
)

sys.path.insert(0, str(ROOT / "scripts"))
from start_services import StartupError, collector_status, next_weekly, prepare_runtime  # noqa: E402

MANIFEST = ROOT / "dify/deploy/manifest.yml"
OWNER = "ssap-managed"
SKILLS = "/workspaces/current/skills"
TOOLS = "/workspaces/current/tool-provider/workflow"
MAX_RESPONSE = 12 * 1024 * 1024
PROMPTS = {"student": STUDENT_AGENT_PROMPT, "staff": STAFF_AGENT_PROMPT, "info": INFO_AGENT_PROMPT,
           "insights": INSIGHTS_AGENT_PROMPT, "suggestions": SUGGESTIONS_AGENT_PROMPT}


class DeploymentError(RuntimeError):
    pass


class ServiceStarting(DeploymentError):
    """A transient network failure while the Dify API is starting."""


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def skill_content(markdown):
    """Compare the YAML metadata and Markdown body, ignoring file serialization."""
    start, separator, content = markdown.lstrip("﻿").replace("\r\n", "\n").partition("\n")
    metadata, end, body = content.partition("\n---\n")
    if start != "---" or not separator or not end:
        raise DeploymentError("Skill 的 SKILL.md 缺少 YAML 元数据")
    return yaml.safe_load(metadata), body.rstrip("\n")


def skill_matches(files, markdown):
    if len(files) != 1 or files[0]["path"] != "SKILL.md":
        return False
    content = files[0].get("content")
    return isinstance(content, str) and skill_content(content) == skill_content(markdown)


# What the Studio writes back when a workflow is merely opened: node sizes and positions, and
# empty defaults. They change the draft hash without anybody editing the workflow.
LAYOUT_KEYS = frozenset({"position", "positionAbsolute", "width", "height", "zIndex", "selected", "parentId", "extent"})
# The Studio also keeps the canvas view (pan and zoom) on the graph itself and saves it whenever
# somebody moves the view, so it is layout too. Without this a start stopped with "草稿在部署后被修改"
# after the workflow had merely been opened and panned (2026-12-09).
GRAPH_LAYOUT_KEYS = frozenset({"viewport"})
# The Studio renders a bound roster Agent's Skills and tools onto the node, then drops them again on
# the next save, and fills in an HTTP node's default retry policy. They mirror the Agent and the
# node schema rather than describe an edit, so comparing them only reports that somebody opened the
# workflow. A retry policy the committed DSL does declare is kept and still compared.
RENDERED_BINDING_KEYS = frozenset({"skill_ids", "tools"})
STUDIO_RETRY_DEFAULT = {"retry_enabled": True, "max_retries": 3, "retry_interval": 100,
                        "retry_backoff": None, "exponential_backoff": None}


def studio_retry_default(value):
    """True for the retry policy the Studio writes when it opens an HTTP node."""
    return isinstance(value, dict) and all(value.get(key) == item for key, item in STUDIO_RETRY_DEFAULT.items())


def workflow_content(workflow):
    """The graph, features and variable definitions of a workflow, without layout or stored values."""
    def strip(value, parent=None):
        if isinstance(value, dict):
            return {key: strip(item, key) for key, item in value.items()
                    if key not in LAYOUT_KEYS and item not in (None, "", [], {})
                    and not (parent == "agent_binding" and key in RENDERED_BINDING_KEYS)
                    and not (key == "retry_config" and studio_retry_default(item))}
        if isinstance(value, list):
            return [strip(item) for item in value]
        return value
    content = {name: workflow.get(name) for name in ("graph", "features")}
    content["graph"] = {key: item for key, item in (content["graph"] or {}).items() if key not in GRAPH_LAYOUT_KEYS}
    content["variables"] = sorted((item.get("id"), item.get("name"), item.get("value_type"))
                                  for item in workflow.get("environment_variables") or [])
    return strip(content)


def verify_publication(kind, expected, published, env):
    nodes = {node["id"]: node["data"] for node in published["graph"]["nodes"]}
    for node in expected["graph"]["nodes"]:
        wanted = node["data"]
        actual = nodes.get(node["id"], {})
        if actual.get("type") != wanted["type"]:
            raise DeploymentError(f"{kind} 发布后节点缺失或类型变化")
        if wanted["type"] == "agent":
            if not wanted.get("agent_binding"):
                raise DeploymentError(f"{kind} 缺少预期的 Agent 绑定")
            bound = actual.get("agent_binding") or {}
            for key in ("agent_id", "current_snapshot_id"):
                if not bound.get(key) or bound[key] != wanted["agent_binding"][key]:
                    raise DeploymentError(f"{kind} 发布后的 Agent 绑定或版本不符")
        if wanted["type"] == "llm":
            if any(actual.get("model", {}).get(k) != wanted["model"][k] for k in ("provider", "name")):
                raise DeploymentError(f"{kind} 发布后的模型不符")
        if wanted["type"] == "trigger-schedule":
            for key in ("frequency", "timezone", "mode"):
                if actual.get(key) != wanted[key]:
                    raise DeploymentError("定期研判的时区或执行计划与仓库不一致")
            if any((actual.get("visual_config") or {}).get(k) != wanted["visual_config"][k]
                   for k in (("on_minute",) if wanted["frequency"] == "hourly" else ("time", "weekdays"))):
                raise DeploymentError("定期研判的执行日期或时间不符")
    variables = {v["name"]: v for v in published.get("environment_variables") or []}
    for variable in expected.get("environment_variables") or []:
        name = variable["name"]
        if name not in env:
            continue
        actual = variables.get(name, {})
        if actual.get("value_type") != variable["value_type"]:
            raise DeploymentError(f"{kind} 发布后的环境变量 {name} 缺失或类型错误")
        # Console may mask secret values. Only verify the local input and the remote definition.
        if variable["value_type"] == "secret" and not env[name]:
            raise DeploymentError(f"{kind} 待写入的密钥 {name} 为空")
        if variable["value_type"] != "secret" and actual.get("value") != env[name]:
            raise DeploymentError(f"{kind} 发布后的环境变量 {name} 值不符")


def private_json(path):
    if path.is_symlink() or not path.is_file():
        raise DeploymentError(f"缺少私有配置文件 {path}")
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise DeploymentError(f"请将私有文件权限设置为 0600：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_private(path, data):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def locked_state(path):
    directory = path.parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = directory / (path.name + ".lock")
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        raise DeploymentError(f"部署锁已存在：{lock}。确认部署进程已结束后可删除空锁目录。") from None
    try:
        yield private_json(path) if path.exists() else {}
    finally:
        lock.rmdir()


def origin(value, *, allow_private_http=False):
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path.rstrip("/"):
        raise DeploymentError("部署地址必须是独立的 HTTP(S) origin")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and (
            allow_private_http or parsed.hostname in {"localhost", "127.0.0.1", "::1"})):
        raise DeploymentError("Dify Console 必须使用 HTTPS 或本机 HTTP")
    return value.rstrip("/")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Http:
    def __init__(self, base):
        self.base = base
        self.cookies = CookieJar()
        self.opener = build_opener(NoRedirect(), HTTPCookieProcessor(self.cookies))

    def request(self, method, path, payload=None, *, multipart=None, headers=None, timeout=60, raw=False):
        request_headers = {"Accept": "application/json", **(headers or {})}
        csrf = next((cookie.value for cookie in self.cookies
                     if cookie.name in ("csrf_token", "__Host-csrf_token")), None)
        if csrf:
            request_headers["X-CSRF-Token"] = csrf
        data = None
        if multipart:
            name, content = multipart
            boundary = secrets.token_hex(16)
            request_headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
            data = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                    "Content-Type: application/zip\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
        elif payload is not None:
            request_headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        request = Request(self.base + path, data=data, headers=request_headers, method=method)
        try:
            response = self.opener.open(request, timeout=timeout)
        except HTTPError as error:
            detail = error.read(2000).decode("utf-8", "replace")
            error.close()
            # Dify validation errors carry a JSON code/message; surface those, never HTML pages or secrets.
            reason = ""
            if detail.startswith("{"):
                try:
                    reason = ": " + str(json.loads(detail).get("message") or "")[:300]
                except ValueError:
                    reason = ""
            if error.code in (502, 503, 504):
                raise ServiceStarting(f"{method} {path.partition('?')[0]} 返回 HTTP {error.code}") from None
            raise DeploymentError(f"{method} {path.partition('?')[0]} 返回 HTTP {error.code}{reason}") from None
        except (URLError, TimeoutError, OSError):
            raise ServiceStarting(f"{method} {path.partition('?')[0]} 连接失败或超时") from None
        with response:
            body = response.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise DeploymentError(f"{method} {path.partition('?')[0]} 响应超过大小限制")
            if raw:
                return response.status, response.headers, body
            try:
                value = json.loads(body) if body else None
            except ValueError:
                raise DeploymentError(f"{method} {path.partition('?')[0]} 未返回 JSON") from None
            return response.status, response.headers, value


class Deployment:
    def __init__(self, config, manifest, state, state_path, docker="docker"):
        self.config = config
        self.docker = docker
        self.spec = manifest
        self.console = Http(origin(config["console_url"]))
        self.state = state
        self.state_path = state_path
        self.platform_url = origin(config["platform_url"], allow_private_http=True)
        self.service_url = origin(config.get("service_url", self.console.base), allow_private_http=True)
        origin(config.get("platform_test_url", "http://localhost:8080"))
        if not config["email"] or not config["password"]:
            raise DeploymentError("Dify 测试工作区账号和密码不能为空")
        owner = [self.console.base, str(UUID(config["workspace_id"]))]
        if state and state.get("target") != owner:
            raise DeploymentError("本地部署状态属于其他 Dify 工作区或地址")
        self.state["target"] = owner
        self.resources = self.state.setdefault("resources", {})
        self.keys = self.state.setdefault("keys", {})
        self.datasets = {}       # logical key -> dataset id
        self.skills = {}         # logical key -> {id, version}
        self.agents = {}         # logical key -> {binding, snapshot}
        self.apps = {}           # logical key -> app id
        # What this run actually re-published on Dify. The student smoke test costs a real Agent
        # turn (a minute or so) and only means something when a workflow, Agent or Skill changed.
        self.changed = set()
        self.tools = {}          # logical key -> workflow tool provider record

    def save(self):
        save_private(self.state_path, self.state)

    def request(self, method, path, payload=None, **options):
        return self.console.request(method, "/console/api" + path, payload, **options)[2]

    def find(self, endpoint, name):
        matches = []
        for page in range(1, 101):
            query = urlencode({"page": page, "limit": 50})
            listing = self.request("GET", endpoint + "?" + query)
            matches.extend(item for item in listing["data"] if item.get("name") == name)
            if not listing.get("has_more") and len(listing["data"]) < 50:
                break
        else:
            raise DeploymentError(f"{endpoint} 列表分页没有结束")
        if len(matches) > 1:
            raise DeploymentError(f"{name} 在 Dify 工作区中重名")
        return matches[0] if matches else None

    def owned(self, logical, endpoint, name, create, *, marker=False):
        record = self.resources.get(logical)
        item = self.find(endpoint, name)
        if not item and name.startswith("智绘学工-") and endpoint in ("/apps", "/agent"):
            previous = None
            for prefix in ("智慧", "智汇"):
                previous = self.find(endpoint, name.replace("智绘", prefix, 1))
                if previous:
                    break
            if previous:
                ident = previous["id"]
                if (not record or record.get("id") != ident) and OWNER not in (previous.get("description") or ""):
                    raise DeploymentError(f"{logical} 的旧名称资源缺少管理记录")
                if record and record.get("id") not in (None, ident):
                    raise DeploymentError(f"{logical} 旧名称资源与本地 ID 不同")
                path = f"{endpoint}/{ident}"
                if endpoint == "/apps":
                    self.request("POST", path + "/name", {"name": name})
                else:
                    detail = self.request("GET", path)
                    fields = ("description", "role", "icon_type", "icon", "icon_background",
                              "use_icon_as_answer_icon", "max_active_requests")
                    self.request("PUT", path, dict({k: detail[k] for k in fields if k in detail}, name=name))
                item = self.find(endpoint, name)
                if not item or item["id"] != ident:
                    raise DeploymentError(f"{logical} 更名后未找到原 ID")
        if item and record and record.get("id") not in (None, item["id"]):
            raise DeploymentError(f"{logical} 的远端 ID 与部署记录不一致")
        if item and not record and (not marker or OWNER not in (item.get("description") or "")):
            raise DeploymentError(f"{name} 已存在，且缺少本项目的管理记录")
        if not item and record and record.get("id"):
            raise DeploymentError(f"{logical} 在远端缺失，请核查原资源后处理部署记录")
        if not item:
            self.resources[logical] = {"name": name}
            self.save()
            item = create()
        record = self.resources.setdefault(logical, {})
        record["name"] = name
        record["id"] = str(UUID(item["id"]))
        self.save()
        return record, item

    # ------------------------------------------------------------------ preflight
    def preflight(self):
        credentials = {
            "email": self.config["email"], "password": b64encode(self.config["password"].encode()).decode(),
            "remember_me": False, "language": "en-US",
        }
        deadline = time.monotonic() + 90
        while True:
            try:
                _, headers, payload = self.console.request("POST", "/console/api/login", credentials, timeout=15)
                break
            except ServiceStarting:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(3)
        if payload.get("result") != "success":
            raise DeploymentError("Dify 工作区登录失败")
        if headers.get("X-Version") != self.spec["dify_version"]:
            raise DeploymentError(f"Dify Console 未报告要求的版本 {self.spec['dify_version']}，检查版本或代理响应头")
        workspace = self.request("GET", "/workspaces/current/summary")
        if workspace["id"] != self.state["target"][1]:
            raise DeploymentError("Dify 当前工作区与部署配置不符")
        if workspace["role"] not in {"owner", "admin"}:
            raise DeploymentError("部署账号需要目标工作区的 Owner 或 Admin 权限")
        live_dsl = self.request("GET", "/app-dsl-version")
        if live_dsl["app_dsl_version"] != self.spec["dsl_version"]:
            raise DeploymentError("Dify DSL 版本不匹配")
        for kind, model in self.spec["models"].items():
            groups = self.request("GET", "/workspaces/current/models/model-types/" + kind)["data"]
            if not any(group.get("provider") == model["provider"] and configured.get("model") == model["name"]
                       and configured.get("status") == "active"
                       for group in groups for configured in group.get("models", [])):
                raise DeploymentError(f"Dify 工作区缺少可用模型：{model['provider']} / {model['name']}")
        self.save()

    # ------------------------------------------------------------------ datasets
    def dataset(self, slug, spec):
        name = spec["name"]
        record, _ = self.owned(f"dataset/{slug}", "/datasets", name, lambda: self.request("POST", "/datasets", {
            "name": name, "description": OWNER, "permission": "only_me", "provider": "vendor",
        }), marker=True)
        dataset_id = record["id"]
        embedding, rerank = (self.spec["models"][kind] for kind in ("text-embedding", "rerank"))
        desired = {"indexing_technique": "high_quality", "embedding_model": embedding["name"],
                   "embedding_model_provider": embedding["provider"],
                   "retrieval_model": {"search_method": "hybrid_search", "reranking_enable": True,
                                       "reranking_mode": "reranking_model", "top_k": 8,
                                       "score_threshold_enabled": False,
                                       "reranking_model": {"reranking_provider_name": rerank["provider"],
                                                           "reranking_model_name": rerank["name"]}}}
        path = f"/datasets/{dataset_id}"
        if record.get("hash") != digest(desired):
            self.request("PATCH", path, desired)
            record["hash"] = digest(desired)
            self.save()
        current = self.request("GET", path)
        if current.get("embedding_model") != embedding["name"]:
            raise DeploymentError(f"{name} 嵌入模型验证失败")
        self.datasets[slug] = dataset_id
        return dataset_id

    def metadata(self, knowledge_key):
        """Ensure each retrieval field has its expected type before any app is published."""
        knowledge = Http(self.console.base)
        auth = {"Authorization": f"Bearer {knowledge_key}"}
        expected_fields = dict.fromkeys(self.spec["metadata_fields"], "string")
        expected_fields.update(dict.fromkeys(self.spec["metadata_numeric_fields"], "number"))
        for ident in self.datasets.values():
            path = f"/v1/datasets/{ident}/metadata"
            _, _, fields = knowledge.request("GET", path, headers=auth)
            field_types = {field["name"]: field["type"] for field in fields["doc_metadata"]}
            for name, field_type in expected_fields.items():
                if name not in field_types:
                    knowledge.request("POST", path, {"name": name, "type": field_type}, headers=auth)
                elif field_types[name] != field_type:
                    raise DeploymentError(f"知识库元数据 {name} 的字段类型必须为 {field_type}")

    def api_key(self, logical, endpoint, create_options, *, revision):
        listed = self.request("GET", endpoint)["data"]
        existing = keys_for_scope(listed, create_options)
        saved = self.keys.get(logical)
        if saved and saved["revision"] == revision and saved["id"] in {item["id"] for item in existing}:
            return saved["token"]
        if saved and create_options.get("dataset_ids") and saved["id"] in {item["id"] for item in listed}:
            # Keep the running platform working until reindexing and both smoke checks finish.
            self.state.setdefault("retired_knowledge_keys", []).append(saved["id"])
            self.keys.pop(logical)
            self.save()
        elif saved and saved["id"] in {item["id"] for item in listed}:
            # Our own earlier key, bound to a dataset set that has since changed (a library was
            # added). Dify keys are immutable, so retire the stale one and issue a fresh key; the
            # platform picks the new token up on the next compose up.
            self.request("DELETE", endpoint + "/" + saved["id"])
            self.keys.pop(logical, None)
            self.save()
            existing = keys_for_scope(self.request("GET", endpoint)["data"], create_options)
            print(f"{logical} 的授权范围已变化，重新签发 Key", flush=True)
        elif saved and not create_options.get("dataset_ids"):
            # An app key whose app id changed (the app was re-created or adopted under a new id):
            # the old key belongs to a different app and cannot be reused here. Drop the record.
            self.keys.pop(logical, None)
            self.save()
            print(f"{logical} 所属应用已变化，重新签发 Key", flush=True)
        elif saved:
            raise DeploymentError(f"{logical} 的 Key 或授权范围与部署记录不一致")
        if existing and not create_options.get("dataset_ids") and endpoint.startswith("/apps/"):
            # Keys on an app this deployment manages but has no local token for (an earlier manual
            # deploy of the same project). Retire them so exactly one key per Chatflow exists.
            for item in existing:
                self.request("DELETE", endpoint + "/" + item["id"])
            existing = []
            print(f"{logical} 清理了 {len(existing) + 1} 个无本地凭据的旧 Key", flush=True)
        elif existing:
            scope = "绑定到这组知识库" if create_options.get("dataset_ids") else "属于此应用"
            raise DeploymentError(f"{logical} 已有{scope}的 Key，但缺少本地凭据。请恢复对应部署记录。")
        result = self.request("POST", endpoint, create_options)
        if not keys_for_scope([result], create_options):
            raise DeploymentError(f"{logical} 的新 Key 授权范围与请求不一致")
        self.keys[logical] = {"id": result["id"], "token": result["token"], "revision": revision}
        self.save()
        return result["token"]

    # ------------------------------------------------------------------ skills
    def skill(self, name, path):
        source = ROOT / path
        content = source.read_text(encoding="utf-8")
        logical = f"skill/{name}"
        record = self.resources.get(logical, {})
        deployed_name = record.get("name", name)
        if not record:
            shared = self.find(SKILLS, name)
            if shared:
                version = shared.get("latest_published_version_id")
                if version:
                    files = self.request("GET", f"{SKILLS}/{shared['id']}/versions/{version}")["files"]
                    if skill_matches(files, content):
                        print(f"复用已发布的 Skill：{name}", flush=True)
                        self.skills[name] = {"id": shared["id"], "version": version}
                        return {"id": shared["id"], "version": version}
                # A same-named Skill with different content belongs to somebody else: deploy under our own name.
                deployed_name = f"ssap-{name}"
                print(f"为本项目部署独立 Skill：{deployed_name}", flush=True)
        if deployed_name != name:
            content = renamed_skill(content, deployed_name)
        expected = digest(skill_content(content))

        def create():
            archive = BytesIO()
            with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
                bundle.writestr("SKILL.md", content)
            return self.request("POST", SKILLS + "/import", multipart=(f"{deployed_name}.zip", archive.getvalue()))

        record, _ = self.owned(logical, SKILLS, deployed_name, create)
        record["name"] = deployed_name
        self.save()
        skill_path = f"{SKILLS}/{record['id']}"
        versions = self.request("GET", skill_path + "/versions")["data"]
        latest = next((version for version in versions if version.get("is_latest")), None)
        # Re-publish when the content digest changed: Dify then serves the new version to every bound Agent.
        if not latest or latest.get("publish_note") != f"{OWNER}:{expected}":
            current = self.request("GET", skill_path)
            files = current.get("files", [])
            if any(entry["path"] != "SKILL.md" for entry in files):
                raise DeploymentError(f"{deployed_name} 存在额外文件，需要核对 Skill 源文件")
            if not skill_matches(files, content):
                self.request("PUT", skill_path + "/files", {
                    "files": [{"path": "SKILL.md", "content": content}], "expected_updated_at": current["updated_at"],
                })
            latest = self.request("POST", skill_path + "/publish", {"publish_note": f"{OWNER}:{expected}"})
            self.changed.add(name)
        self.skills[name] = {"id": record["id"], "version": latest["id"]}
        return self.skills[name]

    # ------------------------------------------------------------------ apps (DSL)
    def draft_edited(self, record, draft, published):
        """True when the draft differs from the version this deployment last wrote in more than layout.

        Opening a workflow in the Studio saves node sizes and positions back into the draft, so an
        unequal hash alone is not an edit. A draft still equal to the version this deployment
        published (bar layout and environment values, which every start sets again) is untouched.
        """
        if not record.get("draft_hash") or record["draft_hash"] == draft.get("hash"):
            return False
        own = published and str(published.get("marked_comment") or "").startswith(OWNER + ":")
        return not (own and workflow_content(draft) == workflow_content(published))

    def load_dsl(self, kind, binding, env):
        """Render the committed DSL for ``kind`` with this workspace's real ids substituted."""
        spec = self.spec["applications"][kind]
        dsl = yaml.safe_load((ROOT / "dify/apps" / spec["file"]).read_text(encoding="utf-8"))
        dsl["dependencies"] = []
        dsl["app"].update(name=spec["name"], description=OWNER)
        dsl["site"]["title"] = spec["name"]
        workflow = dsl["workflow"]
        for node in workflow["graph"]["nodes"]:
            data = node["data"]
            if data.get("type") == "knowledge-retrieval":
                data["dataset_ids"] = [self.datasets[key.removeprefix("dataset:")] for key in data["dataset_ids"]]
            elif data.get("type") == "llm":
                data["model"].update(self.spec["models"]["llm"])
            elif data.get("type") == "agent":
                if binding:
                    data["agent_binding"] = binding
                else:
                    data.pop("agent_binding", None)
        for variable in workflow.get("environment_variables") or []:
            if variable["name"] in env:
                variable["value"] = env[variable["name"]]
        return dsl

    def application(self, kind, binding=None, env=None):
        spec = self.spec["applications"][kind]
        env = env or {}
        dsl = self.load_dsl(kind, binding, env)
        workflow = dsl["workflow"]
        desired = digest([workflow, env])
        publish_note = f"{OWNER}:{desired}"

        def create():
            result = self.request("POST", "/apps/imports", {
                "mode": "yaml-content", "yaml_content": yaml.safe_dump(dsl, allow_unicode=True, sort_keys=False),
            })
            if result.get("status") not in {"completed", "completed-with-warnings"} or not result.get("app_id"):
                raise DeploymentError(f"{kind} 导入未完成，请核对 Dify DSL 兼容性")
            return {"id": result["app_id"]}
        record, _ = self.owned(f"app/{kind}", "/apps", spec["name"], create, marker=True)
        app_id = record["id"]
        self.apps[kind] = app_id
        path = f"/apps/{app_id}/workflows"
        dependencies = self.request("GET", f"/apps/imports/{app_id}/check-dependencies")
        if dependencies.get("leaked_dependencies"):
            raise DeploymentError(f"{kind} 缺少 Dify 插件依赖")
        draft = self.request("GET", path + "/draft")
        published = self.request("GET", path + "/publish")
        if published and published.get("marked_comment") == publish_note:
            if self.draft_edited(record, draft, published):
                raise DeploymentError(f"{kind} 草稿在部署后被修改，请核查 Studio 中的修改")
            record["draft_hash"] = draft["hash"]
        else:
            if self.draft_edited(record, draft, published):
                raise DeploymentError(f"{kind} 草稿存在外部修改，暂停覆盖")
            # Reconcile by *name*: an adopted app may already carry SSAP_API_BASE_URL under an
            # older id. Reuse that id, delete variables the manifest no longer declares, and add
            # the new ones, so the draft never holds two variables with the same name.
            existing = {item["name"]: item for item in draft.get("environment_variables") or []}
            desired_names = {item["name"] for item in workflow.get("environment_variables") or []}
            values, deleted = [], [existing[name]["id"] for name in existing if name not in desired_names]
            for item in workflow.get("environment_variables") or []:
                if item["name"] not in env:
                    continue
                current = existing.get(item["name"]) or {}
                values.append({"id": current.get("id") or item["id"], "name": item["name"],
                               "value_type": item["value_type"], "value": env[item["name"]],
                               "description": item["description"]})
            id_by_name = {item["name"]: item["id"] for item in values}
            graph_text = json.dumps(workflow["graph"], ensure_ascii=False)
            for name, old_id in ((n, existing.get(n, {}).get("id")) for n in desired_names if n in existing):
                if old_id and old_id != id_by_name.get(name):
                    # The committed graph references env vars by *name* ({{#env.NAME#}}), so no id
                    # rewrite is needed; names are what the engine resolves.
                    pass
            body = {"graph": workflow["graph"], "features": workflow["features"], "hash": draft["hash"]}
            if values or deleted:
                body["environment_variable_patch"] = {"environment_variables": values,
                                                       "deleted_environment_variable_ids": deleted}
            self.request("POST", path + "/draft", body)
            record["draft_hash"] = self.request("GET", path + "/draft")["hash"]
            self.save()
            self.request("POST", path + "/publish", {"marked_comment": publish_note})
            self.changed.add(kind)
            record["draft_hash"] = self.request("GET", path + "/draft")["hash"]
            published = self.request("GET", path + "/publish")
            if not published or published.get("marked_comment") != publish_note:
                raise DeploymentError(f"{kind} 发布版本验证失败")
        verify_publication(kind, workflow, published, env)
        record["version"] = published.get("version")
        self.save()
        if spec.get("service_api"):
            if not self.request("GET", f"/apps/{app_id}").get("enable_api"):
                self.request("POST", f"/apps/{app_id}/api-enable", {"enable_api": True})
        return app_id

    # ------------------------------------------------------------------ workflow tools
    def tool(self, kind, app_id):
        """Register (or re-sync) the published workflow app as a Workflow Tool.

        Dify pins a tool provider to the workflow version that existed when it was
        created, so after every republish the provider is updated again.
        """
        tool = self.spec["tools"][kind]
        tools = self.request("GET", "/workspaces/current/tools/workflow")
        if any(item.get("name") == tool["name"] and item.get("workflow_app_id") != app_id for item in tools):
            raise DeploymentError(f"{tool['label']}名称已被其他应用使用")
        query = TOOLS + "/get?" + urlencode({"workflow_app_id": app_id})
        known = next((item for item in tools if item.get("workflow_app_id") == app_id), None)
        current = self.request("GET", query) if known else {}
        provider_id = current.get("workflow_tool_id")
        values = {"name": tool["name"], "label": tool["label"], "description": tool["description"],
                  "icon": tool["icon"],
                  "parameters": [{"name": name, "description": description, "form": "llm"}
                                 for name, description in tool["parameters"].items()]}
        definition = digest(values)
        previous = self.resources.get(f"tool/{kind}", {})
        if not provider_id:
            self.request("POST", TOOLS + "/create", dict(values, workflow_app_id=app_id))
        elif (not current.get("synced") or current.get("name") != tool["name"]
              or current.get("label") != tool["label"] or previous.get("definition") != definition):
            self.request("POST", TOOLS + "/update", dict(values, workflow_tool_id=provider_id))
        current = self.request("GET", query)
        if not current.get("synced") or current["name"] != tool["name"]:
            raise DeploymentError(f"{tool['label']}发布验证失败")
        record = {"provider_type": "workflow", "provider_id": current["workflow_tool_id"],
                  "tool_name": tool["name"], "label": tool["label"], "credential_type": "unauthorized",
                  "workflow_app_id": app_id, "version": current.get("version")}
        self.tools[kind] = record
        self.resources[f"tool/{kind}"] = {"id": current["workflow_tool_id"], "name": tool["name"], "app": app_id,
                                         "definition": definition}
        self.save()
        return record

    # ------------------------------------------------------------------ roster agents
    def agent(self, slug):
        spec = self.spec["agents"][slug]
        logical = f"agent/{slug}"
        record, _ = self.owned(logical, "/agent", spec["name"], lambda: self.request("POST", "/agent", {
            "name": spec["name"], "description": OWNER, "role": spec["role"], "icon_type": "emoji", "icon": spec["icon"],
        }), marker=True)
        agent_id = record["id"]
        path = f"/agent/{agent_id}"
        skill_path = f"/workspaces/current/agents/{agent_id}/skills"
        skills = [self.skills[name] for name in spec["skills"]]
        skill_ids = [skill["id"] for skill in skills]
        bound = self.request("GET", skill_path)
        composer = self.request("GET", path + "/composer")
        active = (composer.get("active_config_snapshot") or {}).get("id")
        prompt = PROMPTS[spec["prompt"]]
        tools = [self.tools[key] for key in spec["workflow_tools"]]
        # Workspace Skills are bound through the skills endpoint (skill_ids), never as
        # ``config_skills`` file references in the Soul: those need a file_id.
        soul = agent_soul(prompt, workflow_tools=tools, skills=[])
        expected = digest([soul, skills])
        if active != record.get("snapshot") and record.get("snapshot"):
            raise DeploymentError(f"{spec['name']} 发布版本存在外部修改")
        if record.get("hash") != expected or not active or bound.get("skill_ids") != skill_ids:
            if bound.get("skill_ids") != skill_ids:
                self.request("PUT", skill_path, {"skill_ids": skill_ids})
            self.request("PUT", path + "/composer", {
                "variant": "agent_app", "agent_soul": soul, "save_strategy": "save_to_current_version",
                "version_note": OWNER,
            })
            self.request("POST", path + "/publish", {"version_note": f"{OWNER}:{expected}"})
            self.changed.add(slug)
            active = (self.request("GET", path + "/composer")["active_config_snapshot"])["id"]
            record.update(hash=expected, snapshot=active)
            self.save()
        app = self.request("GET", path)
        if app.get("enable_api") != spec["enable_api"]:
            self.request("POST", path + "/api-enable", {"enable_api": spec["enable_api"]})
        if app.get("enable_site") != spec["enable_site"]:
            self.request("POST", f"/apps/{app['backing_app_id']}/site-enable", {"enable_site": spec["enable_site"]})
        # Verify the binding the Agent really has: skills and tools, not just what we sent.
        bound = self.request("GET", skill_path)
        if bound.get("skill_ids") != skill_ids:
            raise DeploymentError(f"{spec['name']} 的 Skill 绑定验证失败")
        self.agents[slug] = {"binding_type": "roster_agent", "agent_id": agent_id, "current_snapshot_id": active,
                             "skill_ids": skill_ids, "tools": [t["tool_name"] for t in tools]}
        return self.agents[slug]

    # ------------------------------------------------------------------ webhook path
    def enable_portrait_schedule(self, app_id):
        path = f"/apps/{app_id}/triggers"
        schedules = [t for t in self.request("GET", path)["data"] if t["trigger_type"] == "trigger-schedule"]
        if len(schedules) != 1:
            raise DeploymentError("成长档案更新工作流需要一个定时触发器")
        schedule = schedules[0]
        if schedule["status"] != "enabled":
            self.request("POST", f"/apps/{app_id}/trigger-enable",
                         {"trigger_id": schedule["id"], "enable_trigger": True})
        if not any(t["id"] == schedule["id"] and t["status"] == "enabled"
                   for t in self.request("GET", path)["data"]):
            raise DeploymentError("成长档案定时更新未启用")

    def webhook_path(self, app_id):
        """The in-cluster callback path of the scheduled-insights Webhook, and the schedule enabled.

        The console trigger listing returns the *trigger record* id; the public route uses a
        separate ``webhook_id`` and the shape ``/triggers/webhook/<webhook_id>``. Both triggers
        are enabled here so the weekly schedule actually fires and the fan-out can call back.
        """
        triggers = self.request("GET", f"/apps/{app_id}/triggers")["data"]
        webhook = next((item for item in triggers if item.get("trigger_type") == "trigger-webhook"), None)
        schedule = next((item for item in triggers if item.get("trigger_type") == "trigger-schedule"), None)
        if not webhook:
            raise DeploymentError("定期态势研判应用没有可用的 Webhook 触发器")
        if not schedule:
            raise DeploymentError("定期态势研判缺少定时触发器")
        for item in (webhook, schedule):
            if item.get("status") != "enabled":
                self.request("POST", f"/apps/{app_id}/trigger-enable",
                             {"trigger_id": item["id"], "enable_trigger": True})
        enabled = {item["id"] for item in self.request("GET", f"/apps/{app_id}/triggers")["data"]
                   if item.get("status") == "enabled"}
        if not {webhook["id"], schedule["id"]} <= enabled:
            raise DeploymentError("定期研判触发器未成功启用")
        detail = self.request("GET", f"/apps/{app_id}/workflows/triggers/webhook?node_id=" + webhook["node_id"])
        webhook_id = detail.get("webhook_id")
        if not webhook_id:
            raise DeploymentError("定期态势研判应用没有可用的 Webhook 标识")
        return f"/triggers/webhook/{webhook_id}"

    # ------------------------------------------------------------------ the whole pipeline
    def provision(self, index_cutover):
        self.preflight()
        print("Dify 工作区、版本和模型检查通过", flush=True)
        # 1. Five knowledge bases and the metadata the retrieval filters on.
        for slug, spec in self.spec["datasets"].items():
            self.dataset(slug, spec)
        print(f"知识库就绪：{', '.join(self.datasets)}", flush=True)
        runtime_base = self.service_url + "/v1"
        knowledge_key = self.api_key("knowledge", "/datasets/api-keys",
                                     {"dataset_ids": sorted(self.datasets.values())}, revision=digest(self.datasets))
        self.metadata(knowledge_key)
        knowledge_env = {
            "DIFY_KNOWLEDGE_BASE_URL": runtime_base, "DIFY_KNOWLEDGE_KEY": knowledge_key,
            "DIFY_DATASET_ID": self.datasets["news"],
            "DIFY_DATASETS": ",".join(f"{category}={self.datasets[slug]}"
                                      for slug, spec in self.spec["datasets"].items() for category in spec["categories"]),
            "DIFY_RERANK_PROVIDER": self.spec["models"]["rerank"]["provider"],
            "DIFY_RERANK_MODEL": self.spec["models"]["rerank"]["name"],
            "SSAP_STUDENT_DEPLOYMENT": "1",
        }
        index_cutover(knowledge_env)
        # 2. All Skills, published with a content digest so a changed SKILL.md is re-published.
        for entry in self.spec["skills"]:
            self.skill(entry["name"], entry["path"])
        print(f"Skill 就绪：{len(self.skills)} 个", flush=True)
        token = self.state.setdefault("platform_token", secrets.token_urlsafe(32))
        self.save()
        env = {"SSAP_API_BASE_URL": self.platform_url, "SSAP_DIFY_TOKEN": token}
        # 3. The tool apps that embed no Agent, then their tool providers.
        for kind in ("student-retrieval", "staff-retrieval", "staff-insights", "authorized-data"):
            self.tool(kind, self.application(kind, env=env))
        # 4. The Agents that own no tools (insights, info, suggestions) come first: the
        #    topic-analysis tool embeds the insights Agent, the staff Agent binds that tool, and the
        #    question-suggestions workflow embeds the suggestions Agent.
        for slug in ("insights", "info", "suggestions"):
            self.agent(slug)
        # 5. The topic-analysis tool, now that its embedded Agent exists.
        self.tool("topic-analysis", self.application("topic-analysis", binding=self.agents["insights"], env=env))
        print(f"Workflow Tool 就绪：{len(self.tools)} 个", flush=True)
        # 6. The two Q&A Agents bind their tools and Skills into their Soul.
        for slug in ("student", "staff"):
            self.agent(slug)
        print("Roster Agent 就绪：student / staff / info / insights / suggestions", flush=True)
        # 7. Apps that embed an Agent node.
        ingest_token = self.state.setdefault("ingest_token", secrets.token_urlsafe(32))
        self.save()
        ingest_app = self.application("ingest-review", binding=self.agents["info"],
                                      env=dict(env, SSAP_INGEST_TOKEN=ingest_token))
        self.api_key("ingest-workflow", f"/apps/{ingest_app}/api-keys", {}, revision=ingest_app)
        profile_app = self.application("profile-query", env=env)
        self.api_key("profile-query", f"/apps/{profile_app}/api-keys", {}, revision=profile_app)
        schema_app = self.application("table-schema", binding=self.agents["info"])
        self.api_key("table-schema", f"/apps/{schema_app}/api-keys", {}, revision=schema_app)
        for application, agent in (("knowledge-maintenance", None), ("validity-review", None), ("batch-review", "info"), ("conversation-title", None), ("wall-information", None), ("wall-analysis", "insights"), ("question-router", None), ("growth-portrait", None), ("question-suggestions", "suggestions")):
            app_id = self.application(application, binding=self.agents[agent] if agent else None)
            self.api_key(application, f"/apps/{app_id}/api-keys", {}, revision=app_id)
        self.application("student-qa", binding=self.agents["student"], env=env)
        self.application("staff-assistant", binding=self.agents["staff"], env=env)
        dispatch_token = self.state.setdefault("portrait_dispatch_token", secrets.token_urlsafe(32))
        self.save()
        portrait_schedule = self.application("portrait-schedule", env={
            "SSAP_API_BASE_URL": self.platform_url, "DIFY_PORTRAIT_DISPATCH_TOKEN": dispatch_token})
        self.enable_portrait_schedule(portrait_schedule)
        # Reuse the last callback on subsequent starts to avoid publishing an incomplete schedule.
        schedule_env = dict(env, SSAP_DIFY_PUBLIC_BASE_URL=self.service_url)
        previous = self.state.get("insights_webhook_path")
        if previous:
            schedule_env["SSAP_INSIGHTS_WEBHOOK_PATH"] = previous
        schedule_id = self.application("scheduled-insights", binding=self.agents["insights"], env=schedule_env)
        webhook = self.webhook_path(schedule_id)
        if previous != webhook:
            schedule_env["SSAP_INSIGHTS_WEBHOOK_PATH"] = webhook
            self.application("scheduled-insights", binding=self.agents["insights"], env=schedule_env)
            if self.webhook_path(schedule_id) != webhook:
                raise DeploymentError("定期研判发布后 Webhook 地址变化")
            self.state["insights_webhook_path"] = webhook
            self.save()
        print(f"应用发布完成：{len(self.spec['applications'])} 个", flush=True)
        # 7. One Service API key per Chatflow role.
        for kind, spec in self.spec["applications"].items():
            if spec.get("service_api") and spec.get("chat_role"):
                self.api_key(f"{spec['chat_role']}-chat", f"/apps/{self.apps[kind]}/api-keys", {},
                             revision=self.apps[kind])
        return {
            "DIFY_CHAT_BASE_URL": runtime_base,
            "DIFY_STUDENT_CHAT_KEY": self.keys["student-chat"]["token"],
            "DIFY_TEACHER_CHAT_KEY": self.keys["teacher-chat"]["token"],
            "DIFY_STUDENT_CHAT_APP_ID": self.apps["student-qa"],
            "DIFY_TEACHER_CHAT_APP_ID": self.apps["staff-assistant"],
            **knowledge_env,
            # The workspace's own workflow key, so 工作资料库 can hand an uploaded document to the
            # information Agent without anyone opening the Studio or running a local command.
            "DIFY_INGEST_WORKFLOW_KEY": self.keys["ingest-workflow"]["token"],
            "DIFY_BATCH_REVIEW_KEY": self.keys["batch-review"]["token"],
            "DIFY_MAINTENANCE_KEY": self.keys["knowledge-maintenance"]["token"],
            "DIFY_VALIDITY_REVIEW_KEY": self.keys["validity-review"]["token"],
            "DIFY_PORTRAIT_DISPATCH_TOKEN": dispatch_token,
            "DIFY_GROWTH_PORTRAIT_KEY": self.keys["growth-portrait"]["token"],
            "DIFY_QUESTION_ROUTER_KEY": self.keys["question-router"]["token"],
            "DIFY_CONVERSATION_TITLE_KEY": self.keys["conversation-title"]["token"],
            "DIFY_WALL_INFO_KEY": self.keys["wall-information"]["token"],
            "DIFY_WALL_ANALYSIS_KEY": self.keys["wall-analysis"]["token"],
            "DIFY_PROFILE_QUERY_KEY": self.keys["profile-query"]["token"],
            "DIFY_TABLE_SCHEMA_KEY": self.keys["table-schema"]["token"],
            "DIFY_QUESTION_SUGGESTIONS_KEY": self.keys["question-suggestions"]["token"],
            # The address Dify containers reach the platform on; an uploaded original is served
            # there so the information Agent can read it back.
            "SSAP_PLATFORM_URL": self.platform_url,
            # The host as seen from the containers: a teacher may submit a URL they opened on the
            # host itself, which is a different address from inside the platform container.
            "SSAP_HOST_GATEWAY": urlsplit(self.platform_url).hostname or "",
        }, f"{token}:*"

    def report(self):
        """Resource ids of this deployment, for the run log and the acceptance report."""
        return {"datasets": self.datasets, "skills": self.skills, "agents": self.agents, "apps": self.apps,
                "tools": self.tools, "target": self.state["target"]}
def renamed_skill(markdown, name):
    metadata, body = skill_content(markdown)
    metadata["name"] = name
    return "---\n" + yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False) + "---\n" + body + "\n"


def keys_for_scope(items, create_options):
    requested = set(create_options.get("dataset_ids", []))
    if not requested:
        return items  # The app endpoint already lists keys for one app.
    return [item for item in items if set(item["dataset_ids"]) == requested
            and not item["knowledge_space_ids"]]


def compose(command, *args, env, capture=False):
    result = subprocess.run([*command, *args], cwd=ROOT, env=env, check=False, text=True,
                            stdout=subprocess.PIPE if capture else None)
    if result.returncode:
        raise DeploymentError(f"Docker Compose {args[0]} 执行失败（退出码 {result.returncode}）")
    return result.stdout


@contextmanager
def hold_index_cutover(command, env):
    """Keep the old app online while the maintenance container verifies the indexes."""
    compose(command, "up", "-d", "--wait", "db", env=env)
    compose(command, "build", "validity-check", env=env)
    process = subprocess.Popen(
        [*command, "run", "--rm", "--no-deps", "--interactive", "-T", "validity-check"],
        cwd=ROOT, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    )
    try:
        for line in process.stdout:
            if line.strip() == "SSAP_VALIDITY_READY":
                break
            print(line, end="", flush=True)
        else:
            raise DeploymentError("存量索引检查失败，检索工作流保持原发布版本。请查看检查输出并修复失败资料。")
        yield
    finally:
        process.stdin.close()
        process.stdout.close()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)
    if process.returncode:
        raise DeploymentError("存量索引检查进程异常终止，请检查部署日志")


def smoke(command, env, spec, *, password):
    start_audit = compose(command, "exec", "-T", "app", "python", "scripts/register_fixtures.py",
                          "--student-smoke", env=env, capture=True).strip().splitlines()[-1]
    platform = Http(origin(spec.get("platform_test_url", "http://localhost:8080")))
    platform.request("POST", "/api/login", {"login": "student01", "password": password})
    _, _, answer = platform.request("POST", "/api/questions", {"text": spec["question"]}, timeout=240)
    if answer.get("status") != "answered":
        raise DeploymentError("学生验收问答未完成两项回答")
    normalized = re.sub(r"\s+", "", answer["answer"])
    if not all(text.replace(" ", "") in normalized for text in spec["expected_text"]):
        raise DeploymentError("学生验收问答缺少实习办理材料或宣讲会地点")
    sources = {item["document"]: item["citation_url"] for item in answer.get("sources", [])}
    for fixture in spec["fixtures"]:
        link = sources.get("fixture-" + fixture, "")
        if not re.fullmatch(r"/api/citations/[1-9][0-9]*", link):
            raise DeploymentError(f"学生验收缺少资料引用：{fixture}")
        _, _, body = platform.request("GET", link, raw=True)
        if not body:
            raise DeploymentError(f"学生验收资料附件为空：{fixture}")
    compose(command, "exec", "-T", "app", "python", "scripts/register_fixtures.py",
            "--verify-student-audit", start_audit, env=env)
    print("Dify 学生端验收通过：实际工具调用、两项答复及两条资料引用", flush=True)


def student_roundtrip(command, env, url, password):
    """Ask one question as the demo student and confirm the Agent really ran a retrieval.

    Writes nothing but the question's own audit row, and no answer text is asserted, so this
    works on a workspace that holds real material only. Set DIFY_DEPLOY_SMOKE=1 for the fixture
    smoke test above, which stages the synthetic corpus first.
    """
    mark = ["exec", "-T", "app", "python", "-m", "campus_start_checks", "audit-mark"]
    before = compose(command, *mark, env=env, capture=True).strip().splitlines()[-1]
    platform = Http(origin(url))
    platform.request("POST", "/api/login", {"login": "student01", "password": password})
    _, _, answer = platform.request("POST", "/api/questions",
                                    {"text": "学工办事指引和校园活动有哪些最新资料？"}, timeout=240)
    platform.request("POST", "/api/logout")
    # partial is a real answer too: the Agent ran its retrieval and found some of what was
    # asked for, which is all this check needs on a workspace whose 学工数据 library is still
    # filling up. Only a failure of the Agent itself (unavailable, clarify) is a problem.
    if answer.get("status") not in ("answered", "no_evidence", "partial"):
        raise DeploymentError(f"学生问答未完成（status={answer.get('status')}）")
    verdict = compose(command, *mark, before, env=env, capture=True).strip().splitlines()[-1]
    if verdict != "retrieval-tool-completed":
        raise DeploymentError(f"学生问答缺少实际调用检索工具的审计证据（{verdict}）")
    cited = len(answer.get("sources") or [])
    print(f"学生问答已通过：检索工具已调用，引用 {cited} 条", flush=True)


def teacher_interfaces(url, password, note):
    platform = Http(origin(url))
    platform.request("POST", "/api/login", {"login": "teacher01", "password": password})
    materials = platform.request("GET", "/api/staff/materials?" + urlencode({"search": "实习"}))[2]
    insights = platform.request("GET", "/api/staff/insights")[2]
    reports = platform.request("GET", "/api/staff/insights/reports")[2]
    if not isinstance(materials, list) or not isinstance(insights.get("reports"), list) or not isinstance(reports, list):
        raise DeploymentError("教师资料、研判或报告接口响应格式异常")
    note("teacher", f"已通过教师权限和研判接口检查，已审核报告 {len(reports)} 份")
    for board in ("today", "week"):
        dashboard = platform.request("GET", "/api/staff/campus-wall/dashboard?board=" + board)[2]
        note("dashboard_" + board, dashboard["status"])
    platform.request("POST", "/api/logout")


def teacher_smoke(command, env, url, password, note):
    teacher_interfaces(url, password, note)
    checks = json.loads(compose(command, "exec", "-T", "app", "python", "-m", "campus_start_checks",
                                env=env, capture=True))
    for key in ("retrieval", "intake", "today", "week"):
        note(key, checks[key])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--docker", required=True)
    parser.add_argument("--report", type=Path, help="写入资源 ID 报告（JSON）")
    args = parser.parse_args()
    summary = {"started": datetime.now(timezone.utc).isoformat(), "status": "running", "checks": {}}
    report_path = None

    def note(key, message):
        summary["checks"][key] = message
        print(f"[{key}] {message}", flush=True)
        save_private(report_path, summary)

    try:
        config_path = args.config.resolve()
        config = private_json(config_path)
        spec = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
        state_path = config_path.with_name(config_path.name + ".state.json")
        command = [args.docker, "compose", "--env-file", str(ROOT / ".env")]
        with locked_state(state_path) as state:
            report_path = config_path.with_name(config_path.name + ".startup.json")
            note("version", f"Dify {spec['dify_version']}，DSL {spec['dsl_version']}")
            env = os.environ.copy()
            existing = compose(command, "config", "--environment", env=env, capture=True)
            variables = dict(line.split("=", 1) for line in existing.splitlines() if "=" in line)
            if (variables.get("DEMO_ACCOUNTS_ENABLED", "true").lower() != "true"
                    or not all(variables.get(role + "_DEMO_PASSWORD") for role in ("STUDENT", "TEACHER"))):
                raise DeploymentError("双端验收要求启用 student01、teacher01 并设置密码")
            if network := config.get("network"):
                name = network["name"]
                if not re.fullmatch(r"[a-zA-Z0-9_.-]+", name):
                    raise DeploymentError("Dify Docker 网络名称无效")
                address = str(IPv4Address(network["ipv4_address"])) if network.get("ipv4_address") else None
                override = state_path.with_name(state_path.name + ".compose.json")
                save_private(override, {
                    "services": {
                        "app": {"networks": {"default": {}, "ssap_dify": {"ipv4_address": address} if address else {}}},
                        "validity-check": {"networks": {"default": {}, "ssap_dify": {}}},
                    },
                    "networks": {"ssap_dify": {"external": True, "name": name}},
                })
                command.extend(["-f", str(ROOT / "compose.yaml"), "-f", str(override)])
            deployment = Deployment(config, spec, state, state_path, docker=args.docker)
            note("stage", "检查 Dify 服务和运行时")
            prepare_runtime(args.docker, config, note)
            note("stage", "部署知识库、技能、工具和工作流")
            with ExitStack() as cutover:
                def begin_index_cutover(knowledge_env):
                    cutover.enter_context(hold_index_cutover(command, env | knowledge_env))

                platform_env, platform_token = deployment.provision(begin_index_cutover)
                note("published", f"已检查 {len(deployment.apps)} 个应用、{len(deployment.agents)} 个 Agent、"
                     f"{len(deployment.tools)} 个工具、"
                     f"{len(deployment.skills)} 个技能、{len(deployment.datasets)} 个知识库")
                due = next_weekly(datetime.now(timezone.utc))
                note("schedule", f"定时和 Webhook 触发器已启用，按计划推算下次执行时间 {due.isoformat()}，实际运行待验证")
                # The committed DSLs stay workspace-neutral; record the real bindings privately for the next render.
                save_private(config_path.with_name("agent-binding.json"),
                             {slug: {"binding_type": entry["binding_type"], "agent_id": entry["agent_id"],
                             "current_snapshot_id": entry["current_snapshot_id"]}
                       for slug, entry in deployment.agents.items()})
                if args.report:
                    save_private(args.report, deployment.report())
                env.update(platform_env)
                env["DIFY_INGEST_TOKENS"] = ",".join(filter(None, [
                    variables.get("DIFY_INGEST_TOKENS", ""), f"{state['ingest_token']}:*",
                ]))
                # Keep any operator-configured department tokens; add this deployment's workspace token.
                env["DIFY_INSIGHTS_TOKENS"] = ",".join(filter(None, [
                    entry.strip() for entry in variables.get("DIFY_INSIGHTS_TOKENS", "").split(",")
                ] + [platform_token]))
                note("stage", "构建平台并等待数据库和应用就绪")
                compose(command, "up", "--build", "--wait", env=env)
            note("platform", "数据库和应用已就绪")
            compose(command, "exec", "-T", "app", "python", "-c",
                    "from campus_maintenance import verify_workflow; verify_workflow()", env=env)
            note("knowledge-maintenance", "知识库维护工作流已通过只读核验")
            home = variables.get("CAMPUSWALL_HOME") or str(Path.home() / "apps/wechat/campuswall")
            note("collector", collector_status(home))
            platform_test_url = config.get("platform_test_url", "http://localhost:8080")
            # The synthetic-corpus smoke test stages 13 demo fixtures; it is opt-in so a real-data
            # workspace never gets them registered by a routine start.
            if variables.get("DIFY_DEPLOY_SMOKE", "").lower() == "true":
                note("stage", "学生问答验收（合成语料）")
                smoke(command, env, dict(spec["smoke"], platform_test_url=platform_test_url),
                      password=variables["STUDENT_DEMO_PASSWORD"])
                note("student", "学生问答、引用和工具调用已通过")
            else:
                # One real Agent turn proves the retrieval tool is wired; it says nothing new when
                # nothing on Dify changed in this run. SSAP_STUDENT_SMOKE=1 forces it.
                if deployment.changed or variables.get("SSAP_STUDENT_SMOKE", "").lower() == "true":
                    note("stage", "学生问答检查" + (f"（本次发布：{', '.join(sorted(deployment.changed))}）" if deployment.changed else ""))
                    student_roundtrip(command, env, platform_test_url, variables["STUDENT_DEMO_PASSWORD"])
                    note("student", "学生问答已通过实际检索工具调用，未登记合成语料")
                else:
                    note("student", "Dify 应用、Agent 与技能均未变化，跳过学生问答检查（SSAP_STUDENT_SMOKE=1 可强制）")
            note("stage", "教师端验收和校园墙检查")
            teacher_smoke(command, env, platform_test_url, variables["TEACHER_DEMO_PASSWORD"], note)
            pending = state.get("retired_knowledge_keys", [])
            if pending:
                current_ids = {item["id"] for item in deployment.request("GET", "/datasets/api-keys")["data"]}
                for ident in list(pending):
                    if ident in current_ids and ident != deployment.keys["knowledge"]["id"]:
                        deployment.request("DELETE", "/datasets/api-keys/" + ident)
                    pending.remove(ident)
                    deployment.save()
            summary["checks"]["stage"] = "检查结束"
            summary["status"] = "completed"
            summary["finished"] = datetime.now(timezone.utc).isoformat()
            save_private(report_path, summary)
            print(f"启动报告 {report_path}", flush=True)
    except (StartupError, DeploymentError, KeyError, ValueError, TypeError, OSError) as error:
        # Only print explicitly crafted errors. Other exceptions can contain remote data or secrets.
        message = str(error) if isinstance(error, (StartupError, DeploymentError)) else f"部署配置或响应结构错误（{type(error).__name__}）"
        if report_path and not isinstance(error, OSError):
            summary.update(status="failed", finished=datetime.now(timezone.utc).isoformat(),
                           failure=message.split(": ", 1)[0])
            save_private(report_path, summary)
        print(f"Dify 初始化失败：{message}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
