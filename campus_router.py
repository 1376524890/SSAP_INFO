"""Optional Dify intent workflow. It never handles authentication or documents."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from http.client import HTTPException
from threading import BoundedSemaphore
from urllib.error import URLError
from urllib.parse import urlsplit
import logging
import os

from campus_ai import post_json
from campus_store import classify, student_route

logger = logging.getLogger(__name__)
ROUTES = frozenset(("activity", "policy", "knowledge"))
TIMEOUT = 1.5
WORKERS = 4


def configuration():
    url = os.getenv("DIFY_ROUTER_BASE_URL", "").strip().rstrip("/")
    key = os.getenv("DIFY_ROUTER_WORKFLOW_KEY", "").strip()
    if not url and not key:
        return None
    parts = urlsplit(url)
    if (not key or not parts.hostname or parts.scheme not in ("http", "https")
            or parts.username or parts.password or parts.query or parts.fragment
            or not parts.path.endswith("/v1")):
        raise ValueError("DIFY_ROUTER_BASE_URL（含 /v1）与 DIFY_ROUTER_WORKFLOW_KEY 必须同时配置")
    _ = parts.port
    return DifyRouter(url, key)


class DifyRouter:
    def __init__(self, url, key):
        self.url = url
        self.key = key
        self.slots = BoundedSemaphore(WORKERS)
        self.pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="dify-router")

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)

    def _call(self, question, user_alias):
        payload = post_json(self.url + "/workflows/run", self.key, {
            "inputs": {"question": question},
            "response_mode": "blocking",
            "user": user_alias,
        }, timeout=TIMEOUT)
        data = payload["data"]
        if data["status"] != "succeeded":
            raise ValueError("Router did not succeed")
        intent = data["outputs"]["intent"]
        if not isinstance(intent, str) or intent.strip() not in ROUTES:
            raise ValueError("Unsupported intent")
        return intent.strip()

    def route(self, question, user_alias):
        if not self.slots.acquire(blocking=False):
            return "knowledge"
        try:
            future = self.pool.submit(self._call, question, user_alias)
        except RuntimeError:
            self.slots.release()
            return "knowledge"
        future.add_done_callback(lambda _: self.slots.release())
        try:
            return future.result(timeout=TIMEOUT)
        except (TimeoutError, URLError, HTTPException, OSError, ValueError, KeyError, IndexError, TypeError) as err:
            # Don't log text, credentials or the provider response.
            logger.info("Student intent workflow fallback: %s", type(err).__name__)
            return "knowledge"


def plan(question, document, router, alias):
    local = student_route(question, document)
    if local == "mixed":
        return "knowledge", False
    if local != "knowledge" or not router or classify(question) != "其他议题":
        return local, False
    intent = router.route(question, alias())
    return intent, intent != "knowledge"
