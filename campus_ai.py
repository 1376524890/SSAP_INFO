"""Dify workflow integration receiving only evidence already authorized by the API."""
import hashlib
import json
import logging
import os
from urllib.request import Request, urlopen
from urllib.error import URLError

from pydantic import BaseModel, Field, ValidationError

from campus_store import source_metadata

logger = logging.getLogger(__name__)


class Generated(BaseModel):
    answer: str = Field(min_length=1, max_length=6000)
    citations: list[int] = Field(min_length=1, max_length=4)


def validate_configuration():
    url = os.getenv("DIFY_BASE_URL")
    key = os.getenv("DIFY_WORKFLOW_KEY")
    if bool(url) != bool(key):
        raise ValueError("DIFY_BASE_URL 和 DIFY_WORKFLOW_KEY 必须同时设置")
    if url and not url.startswith(("https://", "http://")):
        raise ValueError("DIFY_BASE_URL 必须是校内 Dify 服务的 HTTP(S) URL")


def answer(question, scope, rows):
    sources = [source_metadata(row) for row in rows]
    if not os.getenv("DIFY_BASE_URL"):
        return {
            "mode": "evidence", "answer": "以下是当前账号可查看的已审核资料。",
            "sources": [dict(source, excerpt=row["body"][:4000]) for source, row in zip(sources, rows)],
        }
    payload = {
        "inputs": {"question": question, "evidence": json.dumps([
            {"citation": index, "title": row["title"], "audience": row["audience"], "content": row["body"][:5000]}
            for index, row in enumerate(rows, 1)
        ], ensure_ascii=False)},
        "response_mode": "blocking",
        "user": hashlib.sha256(scope["login"].encode()).hexdigest(),
    }
    request = Request(os.environ["DIFY_BASE_URL"].rstrip("/") + "/workflows/run",
                      data=json.dumps(payload).encode(),
                      headers={"Authorization": "Bearer " + os.environ["DIFY_WORKFLOW_KEY"],
                               "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=30) as response:
            data = json.load(response)["data"]
        if data["status"] != "succeeded":
            raise ValueError("Dify workflow did not succeed")
        generated = Generated.model_validate(data["outputs"])
        if any(index < 1 or index > len(sources) for index in generated.citations):
            raise ValueError("Workflow returned a citation outside authorized evidence")
    except (URLError, TimeoutError, ValueError, KeyError, TypeError, ValidationError) as error:
        logger.warning("Dify workflow unavailable: %s", type(error).__name__)
        return {"mode": "unavailable", "answer": "问答服务暂不可用，请使用官方办事入口。", "sources": []}
    return {"mode": "generated", "answer": generated.answer,
            "sources": [sources[index - 1] for index in dict.fromkeys(generated.citations)]}
