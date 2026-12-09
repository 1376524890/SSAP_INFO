"""Dify Knowledge API and local authorization for retrieval."""
import json
import math
import os
from datetime import date
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import batched
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request
from uuid import UUID

from campus_dify_chat import opener
from campus_store import today

METADATA = "ssap_version"
VERSION_ID_METADATA = "ssap_version_id"
EFFECTIVE_DAY = "ssap_effective_day"
EXPIRES_DAY = "ssap_expires_day"
NEVER_EXPIRES = date.max.toordinal()


def date_conditions(day):
    return [
        {"name": EFFECTIVE_DAY, "comparison_operator": "≤", "value": day},
        {"name": EXPIRES_DAY, "comparison_operator": "≥", "value": day},
    ]
INDEXABLE = ("政策", "办事指引", "活动", "就业实习", "工作资料")
INDEX_LOCK = 0x5353415044494659
MAX_REPLY = 4 * 1024 * 1024
MAX_QUERY = 250


def review_index_category(category):
    if category == "官方入口":
        return "办事指引"
    return category


class KnowledgeError(RuntimeError):
    """An actionable Dify failure without response bodies or credentials."""


DIFY_ERRORS = (KnowledgeError, KeyError, TypeError, ValueError, AttributeError)


@dataclass(frozen=True)
class Knowledge:
    url: str
    key: str
    dataset: UUID
    provider: str = ""
    model: str = ""
    min_score: float | None = None
    # Category -> dataset id. Dify holds one Classic Knowledge Base per material
    # category; ``dataset`` is the default used when a category is unmapped.
    datasets: dict = field(default_factory=dict, compare=False, hash=False)  # mapping is looked up, never hashed

    def manages(self, category):
        return category in INDEXABLE and (
            os.getenv("SSAP_STUDENT_DEPLOYMENT") != "1" or category in self.datasets
        )

    def dataset_for(self, category):
        """Dataset that holds ``category`` (falls back to the default dataset)."""
        value = self.datasets.get(category)
        return value if isinstance(value, UUID) else (UUID(value) if value else self.dataset)

    def request(self, method, path="", payload=None, *, missing=False, dataset=None):
        route = f"/datasets/{dataset or self.dataset}{path}"
        request = Request(
            self.url + route,
            data=None if payload is None else json.dumps(payload, ensure_ascii=False).encode(),
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                     "Accept": "application/json"},
            method=method,
        )
        try:
            with opener.open(request, timeout=8) as response:
                body = response.read(MAX_REPLY + 1)
        except HTTPError as error:
            code = error.code
            error.close()
            if missing and code == 404:
                return None
            raise KnowledgeError(f"Dify {method} {path.split('?')[0]}: HTTP {code}") from None
        except (URLError, TimeoutError, OSError):
            raise KnowledgeError(f"Dify {method} {path.split('?')[0]}: 连接失败") from None

        if len(body) > MAX_REPLY:
            raise KnowledgeError("Dify 回复超过大小限制")
        if method == "DELETE":
            return None
        try:
            data = json.loads(body)
        except (ValueError, UnicodeError):
            raise KnowledgeError("Dify 返回无效 JSON") from None
        if not isinstance(data, dict):
            raise KnowledgeError("Dify 返回的数据格式有误")
        return data

    def find_documents(self, name, *, dataset=None):
        matches = []
        page = 1
        while True:
            query = urlencode({"keyword": name, "page": page, "limit": 50})
            result = self.request("GET", "/documents?" + query, dataset=dataset)
            matches.extend(UUID(item["id"]) for item in result["data"] if item["name"] == name)
            if not result["has_more"]:
                return matches
            page += 1

    def add_document(self, name, title, body, *, dataset=None, search_summary="", keywords=()):
        """Create one indexed document.

        The indexed text is ``title + category + search_summary + keywords + body``:
        the summary and keywords (approved by a human reviewer, produced by the
        information Agent at ingest time) widen Hybrid Search recall, while the
        body remains the final source of truth for every answer.
        """
        head = [title]
        if search_summary:
            head.append(search_summary)
        if keywords:
            head.append(" ".join(keywords))
        result = self.request("POST", "/document/create-by-text", dataset=dataset, payload={
            "name": name, "text": "\n\n".join(head) + "\n\n" + body,
            "indexing_technique": "high_quality", "doc_form": "text_model",
            "process_rule": {"mode": "automatic"},
        })
        return UUID(result["document"]["id"])

    def set_marker(self, document, marker, *, dataset=None, version_id=None, metadata=None, existing=()):
        """Tag a Dify document with the platform version marker and (optionally) the platform version id.

        ``ssap_version`` is the opaque marker used for permission-scoped retrieval;
        ``ssap_version_id`` is the platform ``campus_versions.id`` the retrieval
        tools return as ``version_id`` so the Agent never has to map markers.
        ``metadata`` carries the document properties the retrieval filters on.
        """
        values = dict(metadata or {}, **{METADATA: str(marker)})
        if version_id is not None:
            values[VERSION_ID_METADATA] = str(version_id)
        fields = {field["name"]: field for field in self.request("GET", "/metadata", dataset=dataset)["doc_metadata"]}
        entries = [{key: entry[key] for key in ("id", "name", "value")} for entry in existing
                   if entry["id"] != "built-in" and entry["name"] not in values]
        for name, value in values.items():
            kind = "number" if type(value) is int else "string"
            field = fields.get(name)
            if field is None:
                field = self.request("POST", "/metadata", dataset=dataset, payload={"name": name, "type": kind})
            if field["type"] != kind:
                raise KnowledgeError(f"Dify 的 {name} 元数据字段类型应为 {kind}")
            entries.append({"id": field["id"], "name": name, "value": value})
        self.request("POST", "/documents/metadata", dataset=dataset, payload={"operation_data": [{
            "document_id": str(document), "metadata_list": entries,
        }]})

    def remove_document(self, document, *, dataset=None):
        self.request("DELETE", f"/documents/{document}", missing=True, dataset=dataset)

    @lru_cache(maxsize=16)
    def embedding(self):
        info = self.request("GET")
        return info["embedding_model_provider"], info["embedding_model"]

    def reranking(self):
        # Without a rerank model Dify scores hybrid hits by weighted vector and keyword similarity.
        if self.provider and self.model:
            return {"reranking_enable": True, "reranking_mode": "reranking_model", "reranking_model": {
                "reranking_provider_name": self.provider, "reranking_model_name": self.model}}
        provider, model = self.embedding()
        return {"reranking_enable": True, "reranking_mode": "weighted_score", "weights": {
            "weight_type": "customized",
            "vector_setting": {"vector_weight": 0.7, "embedding_provider_name": provider,
                               "embedding_model_name": model},
            "keyword_setting": {"keyword_weight": 0.3}}}

    def retrieve(self, question, markers, *, dataset=None, on_day=None, scope=None, legacy=False):
        if not markers:
            return []
        conditions = [{"name": METADATA, "comparison_operator": "is", "value": str(markers[0])}] if len(markers) == 1 else [
            {"name": METADATA, "comparison_operator": "in", "value": [str(marker) for marker in markers]},
        ]
        conditions.extend({"name": name, "comparison_operator": "is", "value": value}
                          for name, value in (scope or {}).items())
        if not legacy:
            conditions.extend(date_conditions((on_day or today()).toordinal()))
        return self.request("POST", "/retrieve", dataset=dataset, payload={
            "query": question,
            "retrieval_model": {
                "search_method": "hybrid_search",
                **self.reranking(),
                "top_k": 12,
                "score_threshold_enabled": False,
                "metadata_filtering_conditions": {
                    "logical_operator": "and",
                    "conditions": conditions,
                },
            },
        })["records"]


def configuration():
    connection = ("DIFY_KNOWLEDGE_BASE_URL", "DIFY_KNOWLEDGE_KEY", "DIFY_DATASET_ID")
    optional = ("DIFY_RERANK_PROVIDER", "DIFY_RERANK_MODEL", "DIFY_MIN_SCORE")
    values = [os.getenv(name, "").strip() for name in connection + optional]
    if not any(values):
        return None
    if not all(values[:3]):
        raise ValueError("Dify 知识库配置须同时填写 " + "、".join(connection))
    url, key, dataset, provider, model, min_score = values
    # DIFY_DATASETS="政策=<uuid>,办事指引=<uuid>,活动=<uuid>,就业实习=<uuid>" maps material
    # categories to their own knowledge bases; unmapped categories use DIFY_DATASET_ID.
    datasets = {}
    for entry in filter(None, (item.strip() for item in os.getenv("DIFY_DATASETS", "").split(","))):
        category, _, ident = entry.partition("=")
        if category in INDEXABLE and ident:
            datasets[category] = UUID(ident)
    if bool(provider) != bool(model):
        raise ValueError("Dify 重排模型须同时填写 " + "、".join(optional[:2]))
    threshold = None
    if min_score:
        try:
            threshold = float(min_score)
        except ValueError:
            threshold = None
        if threshold is None or not math.isfinite(threshold) or threshold < 0:
            raise ValueError("DIFY_MIN_SCORE 须为不小于 0 的数字")
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or not parsed.path.rstrip("/").endswith("/v1")):
        raise ValueError("DIFY_KNOWLEDGE_BASE_URL 必须为以 /v1 结尾的校内 Dify API 地址")
    _ = parsed.port
    return Knowledge(url.rstrip("/"), key, UUID(dataset), provider, model, threshold, datasets)


def matched_segments(records, allowed, min_score=None):
    for record in records:
        segment = record["segment"]
        match = allowed.get(segment["document_id"])
        if not match:
            continue
        version_id, marker = match
        remote = segment["document"].get("doc_metadata")
        if not isinstance(remote, dict) or remote.get(METADATA) != marker:
            raise KnowledgeError("Dify 检索结果的资料版本标记不匹配")
        content = segment.get("sign_content") or segment["content"]
        score = record["score"]
        if content.strip() and math.isfinite(score) and (min_score is None or score >= min_score):
            yield score, version_id, content[:1200]


def evidence(db, knowledge, eligible, question):
    if not eligible:
        return []
    rows = {row["id"]: row for row in eligible}
    mapped = db.execute("""
        SELECT version_id, marker, document_id FROM campus_dify_index
        WHERE dataset_id = %s AND ready AND version_id = ANY(%s)
        ORDER BY version_id
    """, (knowledge.dataset, list(rows))).fetchall()
    hits = []
    for batch in batched(mapped, 50):
        allowed = {str(document): (version_id, str(marker)) for version_id, marker, document in batch}
        records = knowledge.retrieve(question, [marker for _, marker, _ in batch])
        hits.extend(matched_segments(records, allowed, knowledge.min_score))
    result = {}
    for _, version_id, content in sorted(hits, reverse=True):
        if version_id not in result:
            if len(result) == 4:
                continue
            result[version_id] = []
        excerpts = result[version_id]
        if len(excerpts) < 2 and content not in excerpts:
            excerpts.append(content)
    return [dict(rows[version_id], excerpt="\n…\n".join(excerpts))
            for version_id, excerpts in result.items()]
