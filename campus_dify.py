"""Dify Knowledge API and local authorization for retrieval."""
import json
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from itertools import batched
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request
from uuid import UUID

from campus_ai import opener
from campus_store import normalized

METADATA = "ssap_version"
INDEXABLE = ("政策", "办事指引", "活动", "工作资料")
INDEX_LOCK = 0x5353415044494659
MAX_REPLY = 4 * 1024 * 1024
MAX_QUERY = 250
# A rerank model scores near-topic documents alike. When the question itself contains a document's retrieval
# keyword, that document goes first, but only among documents whose scores are this close to the best one.
TRUST_MARGIN = 0.05
TRUST_LENGTH = 3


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

    def request(self, method, path="", payload=None, *, missing=False):
        route = f"/datasets/{self.dataset}{path}"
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

    def find_documents(self, name):
        matches = []
        page = 1
        while True:
            query = urlencode({"keyword": name, "page": page, "limit": 50})
            result = self.request("GET", "/documents?" + query)
            matches.extend(UUID(item["id"]) for item in result["data"] if item["name"] == name)
            if not result["has_more"]:
                return matches
            page += 1

    def add_document(self, name, title, body):
        result = self.request("POST", "/document/create-by-text", {
            "name": name, "text": f"{title}\n\n{body}",
            "indexing_technique": "high_quality", "doc_form": "text_model",
            "process_rule": {"mode": "automatic"},
        })
        return UUID(result["document"]["id"])

    def set_marker(self, document, marker):
        fields = self.request("GET", "/metadata")["doc_metadata"]
        field = next((item for item in fields if item["name"] == METADATA), None)
        if field is None:
            field = self.request("POST", "/metadata", {"name": METADATA, "type": "string"})
        if field["type"] != "string":
            raise KnowledgeError("Dify 的 ssap_version 元数据字段必须为文本")
        self.request("POST", "/documents/metadata", {"operation_data": [{
            "document_id": str(document),
            "metadata_list": [{"id": field["id"], "name": METADATA, "value": str(marker)}],
        }]})

    def remove_document(self, document):
        self.request("DELETE", f"/documents/{document}", missing=True)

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

    def retrieve(self, question, markers):
        return self.request("POST", "/retrieve", {
            "query": question,
            "retrieval_model": {
                "search_method": "hybrid_search",
                **self.reranking(),
                "top_k": 12,
                "score_threshold_enabled": False,
                "metadata_filtering_conditions": {
                    "logical_operator": "or",
                    "conditions": [
                        {"name": METADATA, "comparison_operator": "is", "value": str(marker)}
                        for marker in markers
                    ],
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
    return Knowledge(url.rstrip("/"), key, UUID(dataset), provider, model, threshold)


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


def trusted(keywords, question):
    text = "".join(normalized(question).split())
    return any(len(term) >= TRUST_LENGTH and term in text
               for term in ("".join(normalized(word).split()) for word in keywords))


def ranked(hits, rows, question, reranked):
    """At most four documents by their best segment score.

    Only a rerank model's scores are comparable with TRUST_MARGIN; the weighted scores of the integration
    mode mix BM25 values and are left in Dify's order.
    """
    best = {}
    for score, version_id, _ in sorted(hits, reverse=True):
        best.setdefault(version_id, score)
    order = sorted(best, key=best.get, reverse=True)
    if reranked and order:
        near = [version_id for version_id in order if best[version_id] >= best[order[0]] - TRUST_MARGIN]
        trusted_first = [version_id for version_id in near if trusted(rows[version_id]["keywords"], question)]
        order = trusted_first + [version_id for version_id in near if version_id not in trusted_first] + order[len(near):]
    return order[:4]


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
    order = ranked(hits, rows, question, bool(knowledge.provider and knowledge.model))
    # Dify indexes the title of a longer document as a segment of its own. Such a segment still counts for the
    # document's rank, but it is shown in its place only when nothing of the text itself was found.
    excerpts, title_only = {version_id: [] for version_id in order}, {}
    for _, version_id, content in sorted(hits, reverse=True):
        selected = excerpts.get(version_id)
        if selected is None:
            continue
        if content.strip() == rows[version_id]["title"].strip():
            title_only.setdefault(version_id, content)
        elif len(selected) < 2 and content not in selected:
            selected.append(content)
    return [dict(rows[version_id], excerpt="\n…\n".join(excerpts[version_id] or [title_only.get(version_id, "")]))
            for version_id in order]
